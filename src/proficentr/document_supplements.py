"""Versioned supplements use the registered primary document's historical context."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
from uuid import uuid4

from proficentr.contract_repository import encoded
from proficentr.docx_context import validate_context
from proficentr.docx_engine import generate_document, publish_docx, read_docx, validate_package
from proficentr.document_requirements import missing_requirements, template_program_problems
from proficentr.issued_documents import IssuanceError
from proficentr.students import iso_date

SUPPLEMENT_TYPES = {'dpo_retraining_diploma': 'dpo_retraining_supplement',
                    'po_profession_certificate': 'po_profession_supplement'}


@dataclass(frozen=True, repr=False)
class SupplementReview:
    document_id: int
    template_id: int
    revision: int
    signature: str
    context: dict


class SupplementRepository:
    def __init__(self, issued):
        self.issued = issued
        self.connection = issued.connection
        self.storage = issued.storage
        self.templates = issued.templates

    def suitable_templates(self, document_id):
        document = self.issued.load(document_id)
        kind = SUPPLEMENT_TYPES.get(document.kind)
        if document.state != 'registered' or not kind:
            return []
        return [v for v in self.templates.list_versions(kind) if v.active]

    def _review(self, document_id, template_id):
        document = self.issued.load(document_id)
        self.issued.verify_document(document_id)
        template = next((v for v in self.suitable_templates(document_id) if v.id == template_id), None)
        if template is None:
            raise IssuanceError('Выберите активное приложение к зарегистрированному диплому или свидетельству ПО.')
        context = self.templates.complete_context(json.loads(document.snapshot)['context'])
        context['document'].update(is_draft=False, is_test=False)
        problems = template_program_problems(template.document_type, context)
        if problems:
            raise IssuanceError('\n'.join(problems))
        pending = missing_requirements(self.templates.requirements(template_id, context))
        if pending:
            raise IssuanceError('Заполните сведения приложения: ' + ', '.join(item.key for item in pending))
        revision = self.connection.execute('SELECT coalesce(max(revision),0)+1 FROM issued_document_supplements WHERE document_id=?',
                                           (document_id,)).fetchone()[0]
        signature = sha256(encoded({'primary': asdict(document), 'template': asdict(template),
                                    'revision': revision, 'context': context}).encode()).hexdigest()
        return SupplementReview(document_id, template_id, revision, signature, validate_context(context))

    def prepare(self, document_id, template_id):
        with self.issued.transaction():
            return self._review(document_id, template_id)

    def register(self, document_id, template_id, signature):
        path = None
        try:
            with self.issued.transaction():
                review = self._review(document_id, template_id)
                if signature != review.signature:
                    raise IssuanceError('Сведения приложения или шаблон изменились. Проверьте приложение заново.')
                document = self.issued.load(document_id)
                folder = self.storage.document_directory(iso_date(document.document_date,'Дата документа'), 'issued')
                self.issued._check_path(folder)
                path = generate_document(self.templates.source(template_id), review.context, folder / ('supplement-' + uuid4().hex + '.docx'))
                key = self.connection.execute('INSERT INTO issued_document_supplements '
                    '(document_id,revision,template_id,document_path,document_sha256,context_snapshot) VALUES (?,?,?,?,?,?)',
                    (document_id,review.revision,template_id,path.relative_to(self.storage.root).as_posix(),
                     sha256(path.read_bytes()).hexdigest(),encoded(review.context))).lastrowid
        except BaseException:
            if path is not None:
                self.issued._quarantine(path)
            raise
        return key

    def history(self, document_id):
        return self.connection.execute('SELECT id,revision,template_id,document_path,document_sha256,created_at '
                                       'FROM issued_document_supplements WHERE document_id=? ORDER BY revision DESC',
                                       (document_id,)).fetchall()

    def copy(self, key):
        row = self.connection.execute('SELECT document_path,document_sha256 FROM issued_document_supplements WHERE id=?', (key,)).fetchone()
        if not row or not re.fullmatch(r'documents/[0-9]{4}/[0-9]{2}/issued/supplement-[a-f0-9]{32}\.docx', row[0]):
            raise IssuanceError('Архивное приложение не найдено.')
        path = self.storage.root / row[0]
        self.issued._check_path(path)
        data = read_docx(path)
        if sha256(data).hexdigest() != row[1]:
            raise IssuanceError('SHA-256 приложения не совпадает с реестром. Восстановите резервную копию.')
        validate_package(data)
        return publish_docx(data, self.issued._exports('supplement-copies') / ('copy-' + uuid4().hex + '.docx'))
