import json
from hashlib import sha256
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from govbiz_evaluation_contracts.question_materials import CHECKS, KINDS, draft_error
from rest_framework.test import APIClient

from .artifact_store import read_db_artifact
from .budget import BudgetUnavailable, worker_action
from .execution_contract import ExecutionStatus
from .experiments import dispatch_experiments, experiment_data
from .models import (
    EvaluationArtifact,
    EvaluationBaseline,
    EvaluationBudget,
    EvaluationCaseReview,
    EvaluationDataset,
    EvaluationReview,
    EvaluationRun,
    PromptExperiment,
)
from .services import sync_run

ROOT = "/api/v1/ops/experiments"


@override_settings(
    LLMOPS_LIVE_ENABLED=True,
    LLMOPS_LIVE_FORCE_DISABLED=False,
    LLMOPS_BUDGET_TOKEN="test-budget-key-" * 3,
)
class AutomaticComparisonTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="owner")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.budget = EvaluationBudget.objects.create(
            call_limit=3000, input_token_limit=100000000, output_token_limit=6000000
        )
        body = "공고에 있는 필수 조건과 예외를 구분해 인용하세요."
        self.prompt = {
            "id": str(uuid4()),
            "name": "조건 명시",
            "text": body,
            "sha256": sha256(body.encode()).hexdigest(),
            "version": 2,
        }
        prompts = patch("apps.evaluations.experiments.prompt_snapshot", return_value=self.prompt)
        prompts.start()
        self.addCleanup(prompts.stop)
        self.data = {
            "before": None,
            "after": self.prompt["id"],
            "sources": [self.source(1)],
            "model": "gpt-6-luna",
            "judge_model": "gpt-6-sol",
            "repeats": 1,
        }

    def source(self, i):
        raw = f"""공고명: 제조 혁신 사업 {i}
공식 원문: https://www.bizinfo.go.kr/example?id={i}
사업수행기관
지원센터
신청기간
상시 접수
사업개요
☞ 스마트공장을 구축한 중소기업
사업신청 방법
온라인 접수"""
        with patch("apps.evaluations.experiment_materials.source_document", return_value=raw):
            r = self.client.post(
                ROOT + "/source", {"source_code": "BIZINFO", "source_id": f"P{i}"}, format="json"
            )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertNotIn("questions", r.data)
        self.assertEqual(r.data["characters"], len(raw.split("\n", 2)[2]))
        return r.data["token"]

    def post(self, data, path=""):
        return self.client.post(ROOT + path, data, format="json")

    def approved(self):
        r = self.post(self.data, "/preview")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(
            r.data["usage"]["calls"], (56 * self.data["repeats"] + 2) * len(self.data["sources"])
        )
        return {
            **self.data,
            "plan_hash": r.data["plan_hash"],
            "request_id": str(uuid4()),
            "confirm_paid_run": True,
        }

    def prepare(self):
        data = self.approved()
        r = self.post(data)
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(self.post(data).data["id"], data["request_id"])
        self.assertEqual(r.data["state"], "RUNNING")
        self.assertNotIn("_prompts", r.data["plan"])
        self.assertFalse(EvaluationDataset.objects.exists())
        run = EvaluationRun.objects.get(execution_mode="prepare")
        run.status = "RUNNING"
        run.execution_id = uuid4()
        run.save()
        return run

    def document(self, source):
        def quote(text):
            return {
                "chunk": next(i for i, v in enumerate(source["chunks"]) if text in v),
                "quote": text,
            }

        target = quote("스마트공장을 구축한 중소기업")
        online = quote("온라인 접수")
        period = quote("상시 접수")
        rows = [
            ("접수 시기는?", "상시 접수합니다.", "연말 마감", [period]),
            (
                "어떤 기업이 신청하나요?",
                "스마트공장을 구축한 중소기업입니다.",
                "대기업도 가능",
                [target],
            ),
            ("언제 어디로 신청하나요?", "상시 온라인 접수합니다.", "방문 접수", [period, online]),
            ("선정률은?", "공고에 선정률이 없습니다.", "전원 선정", []),
        ]
        questions = [
            {
                "type": kind,
                "question": source["title"] + " " + question,
                "answer": answer,
                "facts": [answer],
                "forbidden": [claim],
                "evidence": quotes,
            }
            for kind, (question, answer, claim, quotes) in zip(KINDS, rows, strict=True)
        ]
        checks = [{"type": kind, **dict.fromkeys(CHECKS, True)} for kind in KINDS]
        return {"draft": {"questions": questions}, "review": {"checks": checks}}

    def finish(self, run, change=None, missing=False):
        sources = json.loads(read_db_artifact(run.pk, "request.json"))
        results = [self.document(s) for s in sources]
        if change:
            change(results)
        args = (run.pk, uuid4(), run.execution_id, run.execution_spec_sha256)
        worker_action(*args, "claim")
        with self.assertRaises(BudgetUnavailable):
            worker_action(*args, "close")
        for sequence, op in enumerate(run.execution_spec["model_operations"]):
            i = sequence // 2
            if sequence % 2 and (missing or draft_error(sources[i], results[i]["draft"])):
                continue
            worker_action(
                *args,
                "authorize",
                sequence=sequence,
                model=op["model"],
                max_output_tokens=op["max_output_tokens"],
                operation_id=op["id"],
                input_token_count=100,
            )
            worker_action(
                *args,
                "settle",
                sequence=sequence,
                operation_id=op["id"],
                usage={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
            )
        raw = json.dumps({"documents": results}).encode()
        client = APIClient()
        root = f"/internal/llmops/evaluations/{run.pk}"
        headers = {
            "HTTP_AUTHORIZATION": "Bearer " + "test-budget-key-" * 3,
            "HTTP_X_EVALUATION_FLOW_ID": str(run.execution_id),
            "HTTP_X_EVALUATION_WORKER_ID": str(uuid4()),
            "HTTP_X_EVALUATION_SPEC_SHA256": run.execution_spec_sha256,
        }
        self.assertEqual(client.post(root + "/artifact-writer/claim", **headers).status_code, 200)
        original = client.get(f"{root}/artifact-inputs/{run.pk}/request.json", **headers)
        self.assertEqual(json.loads(original.content), sources)
        headers.update(HTTP_X_ARTIFACT_SHA256=sha256(raw).hexdigest(), HTTP_IF_NONE_MATCH="*")
        result = client.put(
            f"{root}/artifacts/capture/capture.json",
            raw,
            content_type="application/octet-stream",
            **headers,
        )
        self.assertEqual(result.status_code, 200, result.data)
        with patch(
            "apps.evaluations.services.orchestration.observe_execution",
            return_value=ExecutionStatus("COMPLETED"),
        ) as observed:
            sync_run(run)
            sync_run(run)
            observed.assert_called_once()
        return PromptExperiment.objects.get()

    def start(self):
        item = self.finish(self.prepare())
        self.assertNotIn("preparation_error", item.plan)
        return item

    def test_bad_quote_skips_review_and_a_negative_review_excludes_entire_document(self):
        self.data["sources"] = [self.source(i) for i in range(3)]

        def reject(results):
            results[0]["draft"]["questions"][0]["evidence"][0]["quote"] = "없는 문장"
            results[1]["review"]["checks"][3]["answer"] = False

        item = self.finish(self.prepare(), reject)
        self.assertEqual(
            [v["error"] for v in item.plan["materials"]], ["EVIDENCE", "CHECK_FAILED", None]
        )
        self.assertEqual(item.plan["cases"], 4)
        self.assertEqual(item.runs.filter(execution_mode="live").count(), 2)
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 61)
        self.assertEqual(self.budget.allocated_output_tokens, 56 * 2000 + 50)

    def test_missing_verification_call_blocks_publication(self):
        item = self.finish(self.prepare(), missing=True)
        self.assertEqual(item.plan["preparation_error"], "INVALID_RESULT")
        self.assertEqual(experiment_data(item)["state"], "FAILED")
        self.assertFalse(EvaluationDataset.objects.exists())

    def test_no_valid_material_refunds_comparison_capacity(self):
        item = self.finish(
            self.prepare(), lambda rows: rows[0]["review"]["checks"][2].update(facts=False)
        )
        self.assertEqual(item.plan["preparation_error"], "NO_VALID_DOCUMENT")
        self.assertFalse(EvaluationDataset.objects.exists())
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 2)
        self.assertEqual(self.budget.allocated_output_tokens, 20)

    def test_preparation_failure_keeps_unknown_charge_and_releases_remaining_budget(self):
        run = self.prepare()
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_output_tokens, 120000)
        args = (run.pk, uuid4(), run.execution_id, run.execution_spec_sha256)
        worker_action(*args, "claim")
        with self.assertRaises(BudgetUnavailable):
            worker_action(
                *args,
                "authorize",
                sequence=2,
                model=self.data["model"],
                max_output_tokens=6000,
                operation_id="material:1:generate",
                input_token_count=100,
            )
        worker_action(
            *args,
            "authorize",
            sequence=0,
            model=self.data["model"],
            max_output_tokens=6000,
            operation_id="material:0:generate",
            input_token_count=100,
        )
        with patch(
            "apps.evaluations.services.orchestration.observe_execution",
            return_value=ExecutionStatus("FAILED"),
        ):
            sync_run(run)
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_output_tokens, 6000)
        self.assertEqual(self.budget.allocated_calls, 1)
        self.assertFalse(EvaluationDataset.objects.exists())
        self.assertEqual(experiment_data(PromptExperiment.objects.get())["state"], "FAILED")

    def test_dispatch_sends_hash_only_and_funds_the_two_preparation_steps(self):
        data = self.approved()
        self.assertEqual(self.post(data).status_code, 201)
        with patch(
            "apps.evaluations.prefect_client.request_json",
            side_effect=[{"id": str(uuid4())}, {"id": str(uuid4())}],
        ) as transport:
            dispatch_experiments(1)
        run = EvaluationRun.objects.get()
        self.assertEqual(run.status, "QUEUED")
        self.assertNotIn("스마트공장", str(transport.call_args_list))
        self.assertNotIn(self.prompt["text"], str(transport.call_args_list))
        worker = APIClient()
        root = f"/internal/llmops/evaluations/{run.pk}/budget/"
        headers = {"HTTP_AUTHORIZATION": "Bearer " + "test-budget-key-" * 3}
        ids = {
            "flow_id": str(run.execution_id),
            "worker_id": str(uuid4()),
            "spec_hash": run.execution_spec_sha256,
        }
        self.assertEqual(
            worker.post(root + "claim", ids, format="json", **headers).status_code, 200
        )
        for sequence, op in enumerate(run.execution_spec["model_operations"]):
            call = {**ids, "sequence": sequence, "operation_id": op["id"]}
            r = worker.post(
                root + "authorize",
                {
                    **call,
                    "max_output_tokens": op["max_output_tokens"],
                    "model": op["model"],
                    "input_token_count": 100,
                },
                format="json",
                **headers,
            )
            self.assertEqual(r.status_code, 200, r.data)
            r = worker.post(
                root + "settle",
                {**call, "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}},
                format="json",
                **headers,
            )
            self.assertEqual(r.status_code, 200, r.data)

    def test_publish_failure_rolls_back_datasets_and_comparisons(self):
        with patch("apps.evaluations.experiments.submit_run", side_effect=BudgetUnavailable):
            item = self.finish(self.prepare())
        self.assertEqual(item.plan["preparation_error"], "PUBLICATION_FAILED")
        self.assertFalse(EvaluationDataset.objects.exists())
        self.assertFalse(item.runs.filter(execution_mode="live").exists())
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 2)

    def test_approval_integrity_and_budget_rollback(self):
        data = self.approved()
        self.assertEqual(self.post({**data, "confirm_paid_run": False}).status_code, 400)
        self.assertEqual(self.post({**data, "repeats": 2}).status_code, 409)
        self.assertEqual(
            self.post({**self.data, "sources": self.data["sources"] * 2}, "/preview").status_code,
            400,
        )
        self.assertEqual(self.post({**self.data, "after": None}, "/preview").status_code, 400)
        self.budget.call_limit = 57
        self.budget.save()
        r = self.post(data)
        self.assertEqual(r.status_code, 409, r.data)
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 0)
        self.assertFalse(EvaluationRun.objects.exists())
        self.assertFalse(EvaluationDataset.objects.exists())
        self.assertFalse(PromptExperiment.objects.exists())

    def test_batch_multiple_groups_and_no_human_review(self):
        self.data.update(sources=[self.source(i) for i in range(15)], repeats=2)
        item = self.start()
        self.assertEqual(item.plan["cases"], 60)
        self.assertEqual(EvaluationDataset.objects.count(), 5)
        self.assertEqual(item.runs.count(), 21)
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 1710)
        self.assertFalse(EvaluationReview.objects.exists() or EvaluationCaseReview.objects.exists())
        self.assertFalse(EvaluationBaseline.objects.exclude(review=None).exists())
        self.client.force_authenticate(get_user_model().objects.create_user(username="other"))
        self.assertEqual(self.client.get(f"{ROOT}/{item.pk}").status_code, 404)

    @patch(
        "apps.evaluations.services.orchestration.executions.create_run",
        side_effect=lambda run: uuid4(),
    )
    def test_before_failure_cancels_waiting_after(self, create):
        item = self.start()
        before, after = item.runs.filter(execution_mode="live").order_by("created_at")
        self.assertEqual(before.live_config["max_model_calls"], 24)
        self.assertEqual(after.live_config["max_model_calls"], 32)
        self.assertEqual(after.execution_spec["model_operations"][-1]["model"], "gpt-6-sol")
        dispatch_experiments(10)
        dispatch_experiments(10)
        create.assert_called_once_with(before)
        before.status = "FAILED"
        before.save(update_fields=["status"])
        dispatch_experiments(10)
        after.refresh_from_db()
        self.assertEqual(after.status, "CANCELLED")
        self.assertEqual(experiment_data(item)["metrics"], [])

    @patch(
        "apps.evaluations.services.orchestration.executions.create_run",
        side_effect=lambda run: uuid4(),
    )
    def test_complete_pairs_are_reported_only_after_both_runs_and_matching_votes(self, create):
        from .artifact_store import ResultsUnavailable
        from .experiments import validate_pair

        item = self.start()
        before, after = item.runs.filter(execution_mode="live").order_by("created_at")
        dataset = before.execution_spec["dataset"]
        self.assertEqual(dataset, after.execution_spec["dataset"])
        self.assertEqual(dataset["managed_snapshot"]["fixture"]["referenceSource"], "ai-generated")
        self.assertEqual(
            dataset["managed_snapshot"]["capture"]["measurementKind"], "generated-example"
        )
        dispatch_experiments(10)
        self.assertEqual(create.call_count, 1)
        old = {
            "status_match": 0.0,
            "citation_recall": None,
            "semantic_faithfulness": 0.8,
            "semantic_answer_relevancy": 0.7,
        }
        new = {**old, "status_match": 1.0, "citation_recall": 1.0, "semantic_faithfulness": 0.9}
        case_ids = dataset["case_ids"]
        before.comparison = {
            "candidate_execution": {"capture_sha256": "a" * 64},
            "cases": [{"case_id": case, "candidate": old} for case in case_ids],
        }
        before.status = "COMPLETED"
        before.save(update_fields=["status", "comparison"])
        dispatch_experiments(10)
        self.assertEqual(create.call_count, 2)
        self.assertIsNone(experiment_data(item)["wins"])
        good = {"facts": [True], "violations": [False]}
        bad = {"facts": [False], "violations": [True]}
        verdict = {"winner": "after", "before": bad, "after": good}
        votes = [{"winner": "B", "A": bad, "B": good}, {"winner": "A", "A": good, "B": bad}]
        capture = {
            "judgeModel": "gpt-6-sol",
            "faithfulnessJudge": {"model": "gpt-6-sol"},
            "answerRelevancyJudge": {"model": "gpt-6-sol"},
            "beforeCaptureSha256": "a" * 64,
            "cases": [
                {"caseId": case, "pairVerdict": verdict, "pairVotes": votes} for case in case_ids
            ],
        }
        after.comparison = {
            "cases": [
                {"case_id": case, "candidate": {**new, "pair_verdict": verdict}}
                for case in case_ids
            ]
        }
        validate_pair(after, after.comparison, capture)
        with self.assertRaises(ResultsUnavailable):
            validate_pair(after, after.comparison, {**capture, "beforeCaptureSha256": "b" * 64})
        after.status = "COMPLETED"
        after.save(update_fields=["status", "comparison"])
        response = self.client.get(f"{ROOT}/{item.pk}").data
        self.assertEqual(response["state"], "COMPLETED")
        self.assertEqual(response["wins"]["after"], 4)
        self.assertEqual(
            response["cases"][0]["question"],
            dataset["managed_snapshot"]["fixture"]["cases"][0]["question"],
        )
        metrics = {v["key"]: v for v in response["metrics"]}
        self.assertEqual(metrics["facts"]["delta"], 1.0)
        self.assertEqual(metrics["violations"]["delta"], -1.0)
        self.assertEqual(metrics["citation_recall"]["measured"], 0)
        self.assertIsNone(metrics["citation_recall"]["delta"])
        self.assertFalse(EvaluationReview.objects.exists())

    def test_long_paragraph_keeps_later_evidence_and_body_order(self):
        from .experiment_materials import _split_body, extract_source

        lines = ["지원 기관", "공고 내용 " * 100, "지원 조건", "신청 기간", "문의처"]
        body = "\n\n".join(lines)
        chunks = _split_body(body)
        self.assertEqual(chunks, [line.strip() for line in lines])
        for text in ("가" * 14000, "초기\n구간\n만\n짧음\n" + "가" * 13980):
            chunks = _split_body(text)
            self.assertLessEqual(len(chunks), 5)
            self.assertTrue(all(0 < len(c) <= 12000 for c in chunks))
            self.assertTrue(all(chunk in text for chunk in chunks))
            self.assertEqual("".join(chunks).replace("\n", ""), text.replace("\n", ""))
        raw = "공고명: 제조 지원\n공식 원문: https://www.bizinfo.go.kr/test\n" + "가" * 14001
        with patch("apps.evaluations.experiment_materials.source_document", return_value=raw):
            with self.assertRaises(ValueError):
                extract_source(self.user, "BIZINFO", "notice")

    def test_official_text_and_signed_inputs(self):
        from .experiment_materials import extract_source, verified_sources

        source = """공고명: 스타기업 지원
공식 원문: https://www.bizinfo.go.kr/test
신청기간
2026.01.12 ~ 2026.11.30
사업개요
기업을 지원하는 사업입니다. 지난 경쟁률 5:1
☞ 강원 글로벌 IP 스타기업(타 지원사업 미참여)
☞ 해외 출원 비용 일부 지원
※ 공고문 3페이지 참조"""
        with patch("apps.evaluations.experiment_materials.source_document", return_value=source):
            proof = extract_source(self.user, "BIZINFO", "notice")
            with self.assertRaises(ValueError):
                extract_source(self.user, "KSTARTUP", "notice")
        docs = verified_sources(self.user, [proof["token"]])
        body = "\n".join(docs[0]["chunks"])
        self.assertEqual(body, source.split("\n", 2)[-1])
        self.assertNotIn("questions", proof)
        with self.assertRaises(ValueError):
            verified_sources(self.user, [proof["token"] + "a"])
        with self.assertRaises(ValueError):
            verified_sources(
                get_user_model().objects.create_user(username="another"), [proof["token"]]
            )

    @override_settings(LLMOPS_LIVE_FORCE_DISABLED=True)
    def test_live_stop_is_enforced(self):
        response = self.post(self.approved())
        self.assertEqual(response.status_code, 400)
        self.assertFalse(EvaluationRun.objects.exists())

    def test_only_assigned_writer_reads_completed_partner_capture(self):
        experiment = self.start()
        before, after = experiment.runs.filter(execution_mode="live").order_by("created_at")
        after.status = "RUNNING"
        after.execution_id = uuid4()
        after.save(update_fields=["prefect_flow_run_id", "status"])
        client = APIClient()
        root = f"/internal/llmops/evaluations/{after.pk}"
        headers = {
            "HTTP_AUTHORIZATION": "Bearer " + "test-budget-key-" * 3,
            "HTTP_X_EVALUATION_FLOW_ID": str(after.execution_id),
            "HTTP_X_EVALUATION_WORKER_ID": str(uuid4()),
            "HTTP_X_EVALUATION_SPEC_SHA256": after.execution_spec_sha256,
        }
        self.assertEqual(client.post(root + "/artifact-writer/claim", **headers).status_code, 200)
        url = f"{root}/artifact-inputs/{before.pk}/"
        name = "capture/capture.json"
        raw = b'{"completed":true}'
        EvaluationArtifact.objects.create(
            run_id=before.pk,
            name=name,
            content=raw,
            sha256=sha256(raw).hexdigest(),
            byte_size=len(raw),
        )
        self.assertEqual(client.get(url + name, **headers).status_code, 409)
        before.status = "COMPLETED"
        before.save(update_fields=["status"])
        self.assertEqual(client.get(url + name, **headers).content, raw)
        self.assertEqual(client.get(url + "request.json", **headers).status_code, 409)
        self.assertEqual(
            client.get(url.replace(str(before.pk), str(uuid4())) + name, **headers).status_code, 409
        )
        self.assertEqual(
            client.get(
                url + name, **{**headers, "HTTP_X_EVALUATION_WORKER_ID": str(uuid4())}
            ).status_code,
            409,
        )
