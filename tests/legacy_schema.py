"""Подготовка прежних схем для тестов миграций без полей P05.2."""

from proficentr import student_repository, program_repository

NEW_FIELDS = {'students': {'sex', 'citizenship_code'}, 'programs': {'dpo_area', 'dpo_group', 'po_profession'}, 'attestation_results': {'theory_result','practical_result'}}


def legacy_columns(connection, table):
    return ','.join(row[1] for row in connection.execute(f'PRAGMA table_info({table})')
                    if row[1] not in NEW_FIELDS.get(table, set()))


def use_legacy_card_fields(patch):
    for module, table in ((student_repository, 'students'), (program_repository, 'programs')):
        fields = tuple(name for name in module.FIELDS if name not in NEW_FIELDS[table])
        patch.setattr(module, 'FIELDS', fields)
        patch.setattr(module, 'DATA_FIELDS', fields[1:])


def remove_admission_schema(connection):
    for name in ('po_exam_requires_parts','issued_education_insert','issued_education_update','supplement_requires_primary','admission_verified_evidence'):
        connection.execute('DROP TRIGGER IF EXISTS ' + name)
    connection.execute('DROP VIEW IF EXISTS dpo_admission_education')
    for table in ('program_files','program_revisions','update_permits','audit_events','accounts','storage_identity','backup_policy','frdo_submission_events','issued_document_supplements','dpo_education_confirmations'):
        connection.execute('DROP TABLE IF EXISTS ' + table)

    for table in ('working_template_generations','template_supplements','working_template_events',
                  'regulatory_links','regulatory_status_events','regulatory_versions','regulatory_documents',
                  'admission_enrollment_checks','admission_checks','admission_document_events','admission_documents',
                  'admission_context_events','admission_rule_history','admission_rules'):
        connection.execute('DROP TABLE '+table)
    for name in NEW_FIELDS["attestation_results"]:
        connection.execute(f'ALTER TABLE attestation_results DROP COLUMN {name}')
    connection.execute('DELETE FROM schema_migrations WHERE version>=16')


def remove_preparation_schema(connection):
    remove_admission_schema(connection)
    connection.execute('DROP TABLE frdo_package_documents')
    connection.execute('DROP TABLE frdo_packages')
    connection.execute('DROP TABLE frdo_change_history')
    connection.execute('DROP TABLE frdo_training_details')
    for table in ("students", "programs"):
        fields = NEW_FIELDS[table]
        for name in fields:
            connection.execute(f'ALTER TABLE {table} DROP COLUMN {name}')
