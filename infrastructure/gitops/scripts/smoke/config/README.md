# 통합 테스트 실행 설정

[검증용 Overlay](../../../applications/overlays/integration-test/)는 Kubernetes 리소스를 생성한다. 이 디렉터리는 Python 실행 스크립트가 읽는다.

- 서비스별 `settings.yaml`은 실행에 필요한 서비스 정보와 허용할 환경변수 이름, Secret 이름과 키를 정의한다. 실제 Secret 값은 저장하지 않는다.
- [registry.yaml](registry.yaml)은 GHCR 초기 실행 시 이미지 참조와 pull Secret 이름, AI 호출 차단 주소와 공고 동기화 간격을 지정한다. 파일의 이미지 digest는 오프라인 검증용이며 실제 배포에서는 같은 커밋의 발행 증빙으로 이미지를 결정한다.

[실행 스크립트](../../local/bootstrap_apps.py)는 Overlay에서 렌더링한 리소스와 허용된 환경변수를 사용한다. CI는 이 결과와 Kustomize 출력을 비교하고 두 종류의 설정 파일이 Overlay에 들어가면 실패한다.
