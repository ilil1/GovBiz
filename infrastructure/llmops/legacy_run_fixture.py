"""격리 smoke에서만 과거 접수와 동일한 REQUESTED 행을 생성한다.

입력은 stdin의 합성 요청과 테스트 사용자 이름이다. 이 프로세스에서만 신규 자료
제한과 최초 dispatch를 비활성화하고 나머지 검증·명세 고정·예산 예약을 실행한다.
"""

import json
import os
import sys
from unittest.mock import patch
from uuid import UUID

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from apps.evaluations import services
from django.contrib.auth import get_user_model

value = json.load(sys.stdin)
user = get_user_model().objects.get(username=value["actor"])
payload = dict(value["payload"])
payload["request_id"] = UUID(payload["request_id"])
with (
    patch.object(services, "require_new_dataset"),
    patch.object(services, "dispatch_run", side_effect=lambda run: run),
):
    run, created = services.submit_run(user=user, **payload)
assert created and run.status == "REQUESTED" and run.prefect_flow_run_id is None
assert run.requested_by_id == user.pk and run.pk == payload["request_id"]
print(json.dumps({"request_id": str(run.pk), "status": run.status}))
