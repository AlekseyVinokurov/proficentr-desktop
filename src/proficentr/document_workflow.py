"""Read the existing business services without creating a second rule store."""
from dataclasses import replace
from datetime import date
import json
from proficentr.contracts import CUSTOMER_TYPES
from proficentr.frdo_submission import current_export, document_history, export_label
from proficentr.issued_documents import IssuedDocument, KINDS, document_kind
from proficentr.admission import AdmissionRepository
from proficentr.attestation_repository import AttestationRepository
from proficentr.document_requirements import DocumentRequirement
from proficentr.issued_repository import IssuedDocumentRepository


class DocumentWorkflow:
    def __init__(self, connection, storage):
        self.connection = connection
        self.storage = storage

    def _linked_records(self, training_id: int):
        """Offer each relevant record separately so an operator never edits an arbitrary draft."""
        rows = self.connection.execute("""
            SELECT 'contract', c.id, c.state, c.number, c.customer_type
              FROM contract_trainings t JOIN contracts c ON c.id=t.contract_id
             WHERE t.training_id=:training AND c.state IN ('draft','registered')
            UNION ALL
            SELECT 'enrollment', o.id, o.state, o.number, NULL
              FROM enrollment_order_trainings t JOIN enrollment_orders o ON o.id=t.order_id
             WHERE t.training_id=:training AND o.state IN ('draft','registered')
            UNION ALL
            SELECT 'assessment', a.id, a.state, a.number, NULL
              FROM attestation_results t JOIN attestation_protocols a ON a.id=t.protocol_id
             WHERE t.training_id=:training AND a.state IN ('draft','registered')
            UNION ALL
            SELECT 'completion', o.id, o.state, o.number, NULL
              FROM completion_order_trainings t JOIN completion_orders o ON o.id=t.order_id
             WHERE t.training_id=:training AND o.state IN ('draft','registered')
            ORDER BY 2
        """, {"training": training_id})
        linked = {}
        for stage, key, state, number, customer in rows:
            linked.setdefault(stage, []).append((key, state, number, customer))
        return linked

    @staticmethod
    def _with_records(requirements, linked):
        for item in requirements:
            if item.key not in linked or not item.action:
                yield item
                continue
            for key, state, number, customer in linked[item.key]:
                title = item.title + (f" · черновик ID {key}" if state == "draft" else f" № {number}")
                status = state
                hint = "Продолжить оформление" if state == "draft" else "Подтвердить фактическое подписание"
                if customer:
                    title += " · " + CUSTOMER_TYPES[customer]
                    if state == "registered":
                        status, hint = item.status, item.next_action
                yield replace(item, title=title, status=status, next_action=hint,
                              action=item.key + "_record", record_id=key)

    def review(self, training_id):
        admission = AdmissionRepository(self.connection,self.storage)
        assessment = admission.review(training_id)
        program = json.loads(admission.trainings.load(training_id).program_snapshot)
        direction = program["direction"]
        kind = document_kind(direction, program["kind"])
        requirements = [DocumentRequirement('admission.'+item.key,item.title,item.status,item.reference,
                        item.reason or 'Открыть приём: получить документ и проверить комплектность',item.required,'admission' if not assessment.historical else '')
                        for item in assessment.items]
        requirements.extend(DocumentRequirement('admission.problem',problem,'absent','Проверка приёма',
                            'Открыть приём и устранить замечание',action='admission' if not assessment.historical else '') for problem in assessment.problems)
        enrolled = self.connection.execute('SELECT 1 FROM training_enrollments WHERE training_id=?',(training_id,)).fetchone()
        result = AttestationRepository(self.connection,self.storage).current_confirmed_result(training_id)
        completed = self.connection.execute('SELECT 1 FROM training_completions WHERE training_id=?',(training_id,)).fetchone()
        issued = IssuedDocumentRepository(self.connection,self.storage)
        document = issued.registered_for(training_id)
        linked = self._linked_records(training_id)
        if enrolled and "contract" in linked:
            linked["contract"] = [row for row in linked["contract"] if row[1] == "registered"]
        contracts = any(row[1] == "registered" for row in linked.get("contract", ()))
        requirements.append(DocumentRequirement(
            "contract", "Договор при платном обучении",
            "verified" if enrolled and contracts else "prepared" if contracts else "absent",
            "273-ФЗ, статьи 53–54; основание и подписание проверяются при зачислении",
            "Проверить подписание и применимые листы в разделе приёма" if contracts
            else "Выбрать заказчика и оформить договор при платном обучении",
            contracts, "contract" if not enrolled or contracts else ""))
        requirements.extend((
            DocumentRequirement('enrollment','Подтверждённый приказ о зачислении','verified' if enrolled else 'absent',
                '273-ФЗ, статья 53','Подготовить приказ и отдельно подтвердить подписание',action='enrollment' if assessment.ready and not enrolled else ''),
            DocumentRequirement('assessment','Квалификационный экзамен ПО' if direction == 'po' else 'Итоговая аттестация ДПО','verified' if result and result[4]=='passed' else 'absent',
                '273-ФЗ, статьи 60, 74, 76','Оформить результат; при неуспехе рассмотреть пересдачу или справку',action='assessment' if enrolled and not completed else ''),
            DocumentRequirement('completion','Подтверждённое завершение обучения','verified' if completed else 'absent',
                'Документальное основание выпуска','Оформить приказ после успешной аттестации',action='completion' if result and result[4]=='passed' and not completed else ''),
            DocumentRequirement('issuance',KINDS[kind],'verified' if document else 'absent',
                '273-ФЗ, статьи 60, 74, 76','Проверить основания выдачи, выбрать шаблон и зарегистрировать документ',action='issuance' if completed and not document else '')))
        if completed and not document:
            row = self.connection.execute("SELECT id FROM issued_documents WHERE training_id=? AND state='draft' ORDER BY id DESC LIMIT 1",(training_id,)).fetchone()
            pending=issued.load(row[0]) if row else IssuedDocument(training_id=training_id,direction=direction,document_date=date.today().isoformat())
            requirements.extend(issued.requirements.review(pending))
        if document:
            from proficentr.document_supplements import SUPPLEMENT_TYPES
            if document.kind in SUPPLEMENT_TYPES:
                exists = self.connection.execute('SELECT 1 FROM issued_document_supplements WHERE document_id=?',(document.id,)).fetchone()
                requirements.append(DocumentRequirement('supplement','Приложение по применимому образцу',
                    'verified' if exists else 'absent','Приложение к основному документу; применимость образца проверяется отдельно',
                    'Открыть приложения и проверить сведения учебных модулей',False,'supplement'))
            history = document_history(self.connection, document.id)
            entry = current_export(history)
            state = entry.state if entry else "absent"
            next_action = {
                "absent": "Проверить сведения и подготовить XLSX",
                "prepared": "Получить XLSX и учесть фактическое направление",
                "sent": "Учесть ответ в журнале пакетов",
                "rejected": "Проверить причину отклонения и исправить сведения",
                "accepted": "Принятие подтверждено. Сохранить исходный пакет",
            }[state]
            requirements.append(DocumentRequirement(
                "frdo", "Сведения ФИС ФРДО · " + export_label(history),
                "verified" if state == "accepted" else state,
                "273-ФЗ, статья 98; официальный шаблон ДПО или ПО", next_action, action="frdo"))
        return tuple(self._with_records(requirements, linked))
