"""Education evidence is separate from frozen admission and qualification records."""
from datetime import date

from proficentr.document_requirements import education_award_requirement
from proficentr.issued_documents import IssuanceError
from proficentr.students import iso_date


class IssuanceRequirements:
    def __init__(self, connection):
        self.connection = connection

    def education_basis(self, training_id):
        row = self.connection.execute('SELECT education_basis FROM dpo_admission_education WHERE training_id=?',
                                      (training_id,)).fetchone()
        return row[0] if row else ''

    def confirmation(self, training_id, issue_date):
        row = self.connection.execute(
            'SELECT id,education_level,document_date,reference,confirmed_on,responsible FROM dpo_education_confirmations '
            'WHERE training_id=? AND document_date<=? ORDER BY id DESC LIMIT 1', (training_id, issue_date)).fetchone()
        return dict(zip(('id','education_level','document_date','reference','confirmed_on','responsible'), row)) if row else None

    def review(self, document):
        return (education_award_requirement(document.direction, self.education_basis(document.training_id),
                self.confirmation(document.training_id, document.document_date), document.document_date),)

    def snapshot(self, document):
        return {'admission_basis': self.education_basis(document.training_id),
                'education_confirmation': self.confirmation(document.training_id, document.document_date)}

    def confirm(self, training_id, *, education_level, document_date, reference, confirmed_on, responsible):
        if education_level not in ('spo','vo'):
            raise IssuanceError('Для выдачи ДПО нужен документ о полученном СПО или высшем образовании.')
        if any(type(value) is not str or not value.strip() or len(value)>2000 for value in (reference,responsible)):
            raise IssuanceError('Укажите реквизиты документа и ответственного (до 2000 знаков).')
        if not iso_date(document_date,'Дата документа СПО/ВО') <= iso_date(confirmed_on,'Дата проверки') <= date.today():
            raise IssuanceError('Дата проверки должна быть между датой документа СПО/ВО и сегодняшней датой.')
        if self.connection.in_transaction:
            raise IssuanceError('Завершите текущую операцию с базой.')
        with self.connection:
            self.connection.execute('BEGIN IMMEDIATE')
            if not self.connection.execute('SELECT 1 FROM training_enrollments WHERE training_id=?', (training_id,)).fetchone():
                raise IssuanceError('Подтверждение выдачи требует существующего зачисления.')
            self.connection.execute('INSERT INTO dpo_education_confirmations '
                '(training_id,education_level,document_date,reference,confirmed_on,responsible) VALUES (?,?,?,?,?,?)',
                (training_id,education_level,document_date,reference.strip(),confirmed_on,responsible.strip()))
