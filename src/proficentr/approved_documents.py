"""Import the N03 local source set through existing versioned repositories."""
from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4
import re
from pathlib import Path
from zipfile import ZipFile

from proficentr.docx_context import DocxError, N03_MANUAL_FIELDS
from proficentr.docx_engine import read_docx, validate_package, validate_template
from proficentr.regulatory_documents import RegulatoryRepository, RegulatoryVersion
from proficentr.working_library import WorkingLibrary

FIELD_MAP = {
    'academic_hours': 'program.hours', 'director_full_name': 'center.director_name',
    'executor_signature_name': 'center.director_name', 'executor_signature_title': 'center.director_position',
    'executor_address': 'center.legal_address', 'executor_authority': 'work.director_authority',
    'executor_bank_details': 'work.organization_bank_details', 'executor_email': 'center.email',
    'executor_ogrn': 'center.ogrn', 'executor_phone': 'center.phone', 'executor_website': 'center.website',
    'license_authority': 'center.license_authority', 'license_date': 'center.license_date',
    'license_number': 'center.license_number', 'program_name': 'program.name',
    'student_full_name': 'student.full_name', 'student_signature_name': 'student.full_name',
    'student_birth_date': 'student.birth_date', 'student_address': 'student.registration_address',
    'student_email': 'student.email', 'student_phone': 'student.phone',
    'study_start_date': 'training.start_date', 'study_end_date': 'training.end_date',
    'study_form': 'work.study_form', 'study_group_or_individual': 'group.name',
    'issue_date': 'issued.date', 'document_number': 'issued.blank_number',
    'document_series': 'issued.blank_series', 'registration_number': 'issued.number',
    'protocol_number': 'protocol.number', 'protocol_date': 'protocol.date',
    'contract_number': 'document.number', 'contract_date': 'document.date',
    'order_number': 'document.number', 'order_date': 'document.date',
    'prior_education_document_details': 'student.education_details',
    'attestation_form': 'work.attestation_form', 'final_attestation_form': 'work.attestation_form',
    'attestation_result': 'work.attestation_result', 'exam_result': 'work.attestation_result',
    'qualification_document_type': 'work.qualification_document_type',
    'total_price': 'contract.total_price', 'total_price_words': 'work.contract_total_words',
    'payment_schedule': 'contract.payment_terms', 'student_price': 'work.training_price',
    'student_count': 'contract.student_count', 'customer_full_name': 'customer.full_name',
    'customer_address': 'customer.legal_address', 'customer_authority': 'customer.authority_basis',
    'customer_bank_details': 'work.customer_bank_details', 'customer_email': 'customer.email',
    'customer_ogrn': 'customer.ogrn', 'customer_phone': 'customer.phone',
}
FIELD_MAP.update({key: 'work.' + key for key in N03_MANUAL_FIELDS})
FIELD_MAP.update(application_date='document.date',consent_date='document.date',chairperson_full_name='protocol.chair')
MODULE_MAP = {'n': 'row_number', 'module_name': 'module_name',
              'module_hours': 'module_completed_hours', 'module_result': 'module_result',
              'module_control_form': 'module_control_form'}
STUDENT_MAP = {'n': 'row_number', 'row_number': 'row_number', 'student_full_name': 'full_name',
               'student_address': 'registration_address', 'student_phone': 'phone',
               'study_start_date': 'start_date', 'study_end_date': 'end_date',
               'program_name': 'program_name', 'program_type_and_direction': 'program_type',
               'student_price': 'training_price', 'attestation_result': 'attestation_result',
               'exam_result': 'attestation_result', 'practical_result': 'practical_result',
               'theory_result': 'theory_result', 'qualification_result': 'qualification',
               'attestation_notes': 'attestation_note', 'protocol_number': 'protocol_number', 'protocol_date': 'protocol_date', 'qualification_document_type': 'qualification_document_type'}
STUDENT_MAP.update({key: key for key in ('application_date', 'distance_learning', 'enrollment_contract_basis', 'enrollment_date', 'attestation_decision', 'study_form')})
FIELD_MAP.update({key: 'work.' + key for key in ('practical_result', 'theory_result')})
REGULATORY_PREFIXES = ('Положение', 'Правила', 'Политика', 'Регламент', 'Инструкция', 'Программа', 'A01.', 'A02.')
TITLES = {'A01.docx': 'Положение об Общем собрании работников', 'A02.docx': 'Положение о Педагогическом совете'}


def template_kind(name):
    """Return existing document type and workflow category for each fillable source."""
    graduation = {'34.1': 'dpo_upskilling_certificate', '34.2': 'dpo_retraining_diploma',
                  '34.3': 'dpo_retraining_supplement', '34.4': 'po_profession_certificate',
                  '34.5': 'po_profession_supplement'}
    if name[:4] in graduation:
        return graduation[name[:4]], 'issued'
    if name.startswith('Договор'):
        return ('contract_legal' if 'юридическим' in name else 'contract_person'), 'contracts'
    if name.startswith('Приложение'):
        return 'other', 'contracts'
    if name.startswith('Заявление'):
        return 'application', 'admission'
    if name.startswith('Согласие'):
        return 'consent', 'admission'
    if name.startswith('Протокол'):
        return ('protocol_po' if name.endswith('_ПО.docx') else 'protocol_dpo'), 'protocols'
    if name.startswith('Приказ_о_зачислении'):
        return 'enrollment_order', 'orders'
    if name.startswith('33_'):
        return 'completion_order', 'orders'
    return 'other', 'orders'


def adapt_template(data):
    """Change only template tags and add control rows; retain every other package part."""
    validate_package(data)
    variables = set()
    original = set()
    output = BytesIO()

    def substitute(xml, collection=None):
        def replace(match):
            key = match[1].strip()
            original.add(key)
            mapping = MODULE_MAP if collection == 'modules' else STUDENT_MAP if collection == 'students' else FIELD_MAP
            if collection == 'commission':
                mapping = {'attestor_name': 'member_full_name', 'attestor_role': 'member_role'}
            if collection == 'students' and key not in mapping and key in FIELD_MAP:
                variables.add(FIELD_MAP[key])
                return '{{ ' + FIELD_MAP[key] + ' }}'
            if key not in mapping:
                raise DocxError('Несопоставленное поле исходного шаблона: ' + key)
            field = mapping[key]
            variables.add(collection + '.' + field if collection else field)
            return '{{ row.' + field + ' }}' if collection else '{{ ' + field + ' }}'
        return re.sub(r'{{\s*(\w+)\s*}}', replace, xml)

    def repeat(match):
        row = match[0]
        keys = set(re.findall(r'{{\s*(\w+)\s*}}', row))
        collection = 'modules' if 'module_name' in keys else 'commission' if 'attestor_name' in keys else 'students' if 'student_full_name' in keys and (keys & {'n', 'row_number', 'attestation_result', 'exam_result', 'qualification_document_type'}) else None
        if not collection:
            return substitute(row)
        if collection == 'students' and 'n' not in keys and 'row_number' not in keys:
            row = re.sub(r'(<w:t[^>]*>)1(</w:t>)', lambda m: m[1] + '{{row_number}}' + m[2], row, count=1)
        control = '<w:tr><w:tc><w:p><w:r><w:t>{%tr ' + 'for row in ' + collection + ' %}</w:t></w:r></w:p></w:tc></w:tr>'
        end = '<w:tr><w:tc><w:p><w:r><w:t>{%tr endfor %}</w:t></w:r></w:p></w:tc></w:tr>'
        return control + substitute(row, collection) + end

    with ZipFile(BytesIO(data)) as source, ZipFile(output, 'w') as destination:
        for part in source.infolist():
            content = source.read(part)
            if part.filename.startswith('word/') and part.filename.endswith('.xml'):
                xml = content.decode('utf-8')
                # Process rows first, then only tags not already mapped to dotted paths.
                xml = re.sub(r'<w:tr(?:\s[^>]*)?>.*?</w:tr>', repeat, xml, flags=re.S)
                content = substitute(xml).encode('utf-8')
            destination.writestr(part, content)
    result = output.getvalue()
    validate_template(result)
    return result, sorted(variables), sorted(original)


def import_workflow(document_type, source_name):
    """Classify only at the import boundary; runtime uses persisted workflow keys."""
    if document_type == 'contract_legal':
        return 'corporate_contract'
    if source_name.startswith('Приложение_2_'):
        return 'corporate_individual_sheet'
    return ''


def _known_template(items, name, digest):
    named = [item for item in items if item.get('source_name') == name]
    hashed = [item for item in items if item.get('source_sha256') == digest]
    matched = [item for item in hashed if item.get('source_name') == name] or hashed or named
    codes = {item['code'] for item in matched}
    if len(codes) > 1:
        raise DocxError('Неоднозначный источник. Загрузите редакцию через карточку конкретного шаблона.')
    return matched[-1] if matched else None


def _known_regulation(registry, versions, name, digest):
    marker = 'N03: ' + name
    hashed = [v for v in versions if v.docx_sha256 == digest]
    matches = [v for v in hashed if v.note == marker] or hashed or [v for v in versions if v.note == marker]
    if len({v.document_id for v in matches}) > 1:
        raise DocxError('Неоднозначный источник. Загрузите редакцию через карточку нормативного документа.')
    return registry.history(matches[-1].document_id)[0] if matches else None


def import_set(connection, storage, source):
    from proficentr.access import require_admin
    require_admin(connection)
    """Validate all sources before writes. Reruns resume safely without duplicate editions."""
    source = Path(source).absolute()
    if any(p.is_symlink() for p in (source, *source.parents)):
        raise DocxError('Символические ссылки исходного комплекта запрещены.')
    prepared = []
    known = [json.loads(row[0]) for row in connection.execute(
        "SELECT catalog_snapshot FROM working_template_events WHERE code GLOB 'n03_*' ORDER BY id")]
    registry = RegulatoryRepository(connection, storage)
    regulations = [registry.load(row[0]) for row in connection.execute(
        "SELECT id FROM regulatory_versions WHERE note LIKE 'N03: %' ORDER BY id")]
    for path in sorted(source.glob('*.docx')):
        if path.is_symlink():
            raise DocxError('Символические ссылки исходных файлов запрещены.')
        data = read_docx(path)
        validate_package(data)
        with ZipFile(BytesIO(data)) as package:
            fillable = any(b'{{' in package.read(n) for n in package.namelist() if n.startswith('word/') and n.endswith('.xml'))
        if fillable:
            adapted, variables, originals = adapt_template(data)
            kind, category = template_kind(path.name)
            existing = _known_template(known, path.name, sha256(data).hexdigest())
            code = existing['code'] if existing else 'n03_' + uuid4().hex
            item = dict(code=code, name=path.stem.replace('_', ' '), category=category,
                        scenario='N03', document_type=kind, variant=code, path='', background=None,
                        group=any(v.startswith('students.') for v in variables), pdf=False,
                        required_variables=[v for v in variables if v not in ('issued.blank_series', 'issued.blank_number')],
                        variables=variables, version=1, sha256=sha256(adapted).hexdigest(),
                        program_kind='dpo_upskilling' if 'Протокол_итоговой_аттестации_повышение' in path.name else 'dpo_retraining' if 'Протокол_итоговой_аттестации_профессиональная' in path.name else '',
                        source_name=path.name, source_sha256=sha256(data).hexdigest(), original_variables=originals)
            if existing:
                for key in ('name','category','document_type','variant','program_kind','source_name'):
                    item[key] = existing[key]
            item['workflow'] = existing.get('workflow', import_workflow(item['document_type'],item['source_name'])) if existing else import_workflow(kind,path.name)
            prepared.append(('template', path, adapted, item))
        else:
            category = 'local' if path.name.startswith(REGULATORY_PREFIXES) else 'orders' if 'Приказ' in path.name or path.name == 'A01-A02_prikaz.docx' else 'founder' if path.name.startswith('Решение') else 'other'
            existing = _known_regulation(registry, regulations, path.name, sha256(data).hexdigest())
            prepared.append(('regulatory', path, data, (category, existing)))
    if not prepared:
        raise DocxError('Исходный комплект DOCX не найден.')
    library = WorkingLibrary(connection, storage)
    registry = RegulatoryRepository(connection, storage)
    result = {'templates': 0, 'local_regulations': 0, 'supporting_documents': 0}
    for kind, path, data, metadata in prepared:
        if kind == 'template':
            library.install_local(metadata, data)
            result['templates'] += 1
            continue
        title = TITLES.get(path.name, path.stem.replace('_', ' '))
        marker = 'N03: ' + path.name
        metadata, existing = metadata
        if existing:
            existing = registry.history(existing.document_id)[0]
            title, metadata, marker = existing.title, existing.category, existing.note
        if not existing or existing.docx_sha256 != sha256(data).hexdigest():
            registry.add(RegulatoryVersion(title=title, category=metadata, note=marker, readiness='final'),
                         docx=path, previous_id=existing.id if existing else None)
        else:
            registry.read_file(existing.id, 'docx')
        result['local_regulations' if metadata == 'local' else 'supporting_documents'] += 1
    return result
