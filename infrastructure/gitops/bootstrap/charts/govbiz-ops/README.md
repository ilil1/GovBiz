# GovBiz Ops

Ops API와 선택적으로 실행하는 `ops-sync`가 같은 Pod에 배치됩니다. 두 컨테이너와
배포 전 마이그레이션 Job은 같은 이미지와 환경변수, Secret 참조를 사용합니다.
동시에 두 인스턴스가 실행되지 않도록 복제 수를 1로 고정하고 `Recreate`로 교체합니다.

기본 환경에서는 마이그레이션 Job을 PreSync로 실행합니다. 로컬·EKS 자동 배포는 이 Job의
설정으로 `prepare`와 `resume` 두 Job을 생성하고 전체 배포 전후에 실행합니다.

Ops 관리자 실행 추적 조회는 `opsTraces.enabled: true`로 켭니다. 기본값은 `false`이며
`ops-service`에만 적용할 수 있습니다. 기존 프로젝트의 `LANGFUSE_PUBLIC_KEY`,
`LANGFUSE_SECRET_KEY`를 같은 namespace의 전용 `ops-langfuse` Secret에 준비합니다.
API·sync·migration은 이 두 키만 참조합니다. `env`나 `secretKeys`에 같은 키를 중복 등록하면
렌더링을 거절합니다. 기존 `ops-runtime`과 암호화 백업 범위는 변경하지 않습니다.
