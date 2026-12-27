"""Shared requirement results for business guards, document rendering and operator views."""
from dataclasses import dataclass
from typing import Mapping, Sequence

MIN_HOURS = {'dpo_upskilling': 16, 'dpo_retraining': 250}
GRADUATION_PROGRAMS = {
    'dpo_upskilling_certificate': ('dpo_upskilling',),
    'dpo_retraining_diploma': ('dpo_retraining',),
    'dpo_retraining_supplement': ('dpo_retraining',),
    'po_profession_certificate': ('po_initial_training', 'po_retraining', 'po_upskilling'),
    'po_profession_supplement': ('po_initial_training', 'po_retraining', 'po_upskilling'),
}


@dataclass(frozen=True)
class DocumentRequirement:
    key: str
    title: str
    status: str
    reference: str
    next_action: str = ''
    required: bool = True
    action: str = ''
    record_id: int | None = None

    @property
    def complete(self) -> bool:
        return not self.required or self.status in ('verified', 'not_required')


def program_problems(program: Mapping) -> tuple[str, ...]:
    minimum = MIN_HOURS.get(program['kind'])
    if minimum and program['hours'] < minimum:
        return (f"Программа «{program.get('full_name', program.get('name', ''))}»: минимум {minimum} академических часов (приказ Минобрнауки № 266).",)
    return ()


def template_requirements(context: Mapping, variables: Sequence[str]) -> tuple[DocumentRequirement, ...]:
    def value_at(value, keys):
        if not keys:
            return value
        if isinstance(value, list):
            return [value_at(row, keys) for row in value]
        return value_at(value.get(keys[0]), keys[1:]) if isinstance(value, dict) else None

    def missing(value):
        if isinstance(value, list):
            return not value or any(missing(item) for item in value)
        return value is None or value == ''

    return tuple(DocumentRequirement(
        variable, field_title(variable), 'absent' if missing(value_at(context, variable.split('.'))) else 'verified',
        'Обязательное поле выбранной версии шаблона', 'Заполнить дополнительные сведения')
        for variable in variables)


def missing_requirements(requirements: Sequence[DocumentRequirement]) -> tuple[DocumentRequirement, ...]:
    return tuple(item for item in requirements if not item.complete)


def template_program_problems(document_type: str, context: Mapping, program_kind: str = '') -> tuple[str, ...]:
    program = context.get('program', {})
    allowed = GRADUATION_PROGRAMS.get(document_type)
    if allowed and program.get('kind') not in allowed:
        return ('Выпускной шаблон не соответствует виду образовательной программы.',)
    if program_kind and program.get('kind') != program_kind:
        return ('Шаблон протокола не соответствует виду образовательной программы.',)
    if document_type == 'protocol_po' and program.get('direction') != 'po':
        return ('Протокол ПО требует программу профессионального обучения.',)
    if document_type == 'protocol_dpo' and program.get('direction') != 'dpo':
        return ('Протокол ДПО требует программу ДПО.',)
    return ()


# Federal admission gates cannot become optional through local rule configuration.
MANDATORY_ADMISSION = {
    'dpo_education': ('dpo', 'evidence', 'admission_education'),
    'po_profession_retraining': ('po_retraining', 'evidence', 'prior_profession'),
    'po_profession_upskilling': ('po_upskilling', 'evidence', 'prior_profession'),
    'po_approved': ('po', 'condition', 'approved_program'),
    'po_initial_eligibility': ('po_initial_training', 'condition', 'first_profession'),
    'po_upskilling_profile': ('po_upskilling', 'condition', 'same_profession'),
}


def mandatory_rule_problem(rule) -> str:
    expected = MANDATORY_ADMISSION.get(rule.rule_key)
    if expected and ((rule.program_kind, rule.document_type, rule.scope) != expected
                     or rule.source != 'law' or not rule.required or not rule.active
                     or rule.program_id is not None or rule.condition_tag or rule.waiver_allowed):
        return 'Обязательное федеральное условие нельзя отключить или сузить: ' + rule.rule_key + '.'
    return ''


def education_award_requirement(direction: str, admission_basis: str, confirmation: Mapping | None,
                                issue_date: str) -> DocumentRequirement:
    reference = '273-ФЗ, часть 16 статьи 76; документы 17.12.2026, положение о выдаче, п. 2.4'
    if direction != 'dpo' or admission_basis in ('spo', 'vo'):
        return DocumentRequirement('education_award', 'СПО/ВО для выдачи ДПО', 'verified', reference)
    complete = bool(confirmation and confirmation['document_date'] <= issue_date)
    return DocumentRequirement('education_award', 'Документ о полученном СПО/ВО',
        'verified' if complete else 'absent', reference,
        'Подтвердить получение СПО/ВО и дату документа. Завершение ДПО не заменяет получение СПО/ВО.',action='issuance')


def assessment_requirements(direction: str, results: Sequence[Mapping]) -> tuple[DocumentRequirement, ...]:
    if direction!='po':
        return ()
    return tuple(DocumentRequirement('assessment.'+field+'.'+str(row['training_id']),title,
            'verified' if row.get(field,'').strip() else 'absent','273-ФЗ, статья 74',
            'Указать фактический результат части квалификационного экзамена')
        for row in results if row['result']=='passed'
        for field,title in (('theory_result','Теоретическая часть квалификационного экзамена'),
                            ('practical_result','Практическая часть квалификационного экзамена')))

ROOT_TITLES = {'center':'Учебный центр','student':'Слушатель','students':'Слушатели','customer':'Заказчик',
    'program':'Программа','training':'Обучение','group':'Группа','document':'Документ','issued':'Выпускной документ',
    'protocol':'Протокол','contract':'Договор','admission':'Приём','work':'Дополнительные сведения',
    'modules':'Учебные модули','commission':'Проводившие аттестацию','documents':'Документы'}
FIELD_TITLES = {
    'full_name':'ФИО / полное наименование','name':'Наименование','hours':'Академические часы',
    'number':'Регистрационный номер','date':'Дата документа','birth_date':'Дата рождения',
    'registration_address':'Адрес регистрации','phone':'Телефон','email':'Электронная почта',
    'start_date':'Начало обучения','end_date':'Окончание обучения','study_form':'Форма обучения',
    'blank_series':'Серия бланка','blank_number':'Номер бланка','qualification':'Присвоенная квалификация',
    'qualification_grade':'Разряд / класс / категория','row_number':'№ строки','program_name':'Программа',
    'module_name':'Дисциплина / модуль','module_completed_hours':'Освоенные часы',
    'module_result':'Результат','module_control_form':'Форма контроля','member_full_name':'ФИО',
    'member_role':'Роль при аттестации','member_role_and_position':'Роль и должность',
    'training_price':'Индивидуальная стоимость обучения','total_price':'Общая стоимость договора',
    'payment_terms':'Порядок оплаты','contract_total_words':'Общая стоимость прописью',
    'secretary_full_name':'ФИО секретаря','chairperson_full_name':'ФИО председателя','chair':'Председатель',
    'license_details':'Полные реквизиты лицензии','professional_activity_statement':'Формулировка профессиональной деятельности',
    'qualification_statement':'Формулировка присвоения квалификации','profession_name':'Профессия / должность',
    'qualification_result':'Результат присвоения квалификации','program_type_and_direction':'Вид и направление программы',
    'distance_learning':'Применение электронного обучения / ДОТ','executor_inn_kpp':'ИНН / КПП исполнителя',
    'executor_representative_title_name_genitive':'Должность и ФИО представителя исполнителя в родительном падеже',
    'customer_inn_kpp':'ИНН / КПП заказчика','customer_representative_title_name_genitive':'Должность и ФИО представителя заказчика в родительном падеже',
    'customer_signature_name':'ФИО подписанта заказчика','customer_signature_title':'Должность подписанта заказчика',
    'vat_terms':'Условия НДС','admission_documents_list':'Перечень документов приёма',
    'admission_qualification_details':'Сведения о допуске и квалификации','application_date':'Дата заявления',
    'student_agreement_date':'Дата индивидуального листа','student_agreement_number':'Номер индивидуального листа',
    'student_payment_schedule':'Индивидуальный порядок оплаты','specification_date':'Дата спецификации',
    'specification_version':'Редакция спецификации','enrollment_contract_basis':'Договорное основание зачисления',
    'enrollment_date':'Дата зачисления','dismissal_date':'Дата отчисления',
    'attestation_authority_basis':'Основание полномочий проводивших аттестацию',
    'attestation_authority_details':'Реквизиты полномочий','attestation_decision':'Решение по результатам аттестации',
    'attestation_notes':'Примечания к аттестации','attestor_name':'ФИО проводившего аттестацию',
    'attestor_role':'Роль проводившего аттестацию','quorum_details':'Сведения о кворуме',
    'commission_present_details':'Присутствовавшие члены комиссии','employer_representative_details':'Представитель работодателя',
    'attestation_result':'Результат итоговой аттестации','attestation_form':'Форма итоговой аттестации',
    'theory_result':'Результат теоретической части','practical_result':'Результат практической части',
}


def field_title(variable: str) -> str:
    root,field=variable.split('.',1)
    return ROOT_TITLES.get(root,root)+': '+FIELD_TITLES.get(field,field)
