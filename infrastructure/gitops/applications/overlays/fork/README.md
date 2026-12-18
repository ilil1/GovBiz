# 개인 포크 배포

현재 포크 배포는 검증된 커밋을 기준으로 수동 계획을 생성합니다. [별도 배포 브랜치와 PR 자동화](../../../docs/deployment-candidates.md)는 비활성 상태입니다.

[배포 후보 생성기](../../../scripts/release/deployment_candidate.py)는 검증한 이미지와 설정으로 서비스별
`applications/overlays/fork/<서비스>/kustomization.yaml`을 메모리에서 생성합니다.
파일을 별도로 커밋하지 않으며, 오프라인 검증에서는 임시 디렉터리에 풀어 같은 커밋의
`../../../base/<서비스>`와 함께 빌드합니다.

공개 이미지의 수동 배포 계획은 검증한 소스 SHA의 Base에 `spec.source.kustomize.patches`를 적용합니다.
이 경우 생성한 Overlay 파일이 소스 브랜치에 존재할 필요가 없습니다.
두 경로 모두 검증된 입력만 사용하며, Git에 Secret 값이나 개인 설정을 저장하지 않습니다.
