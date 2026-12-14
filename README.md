# hospital-map-seoul

병원 주변 지도 (서울 버전, 부산 병원 포함 4곳 비교)

화면 주소: https://bearmin1235.github.io/hospital-map-seoul/

## 자동 갱신
- 매일 새벽 3시 17분(한국 시각)에 Actions의 update-data가 자동 실행됨
- 병원: 건강보험심사평가원 병원정보서비스, 병원 4곳 반경 10km, 종별(상급종합·종합병원·병원·요양병원·의원)
- 인구: 행정안전부 행정동별(통반단위) 성/연령별 주민등록 인구수, 새 달 자료가 나오면 반영
- 경계: vuski/admdongkor 새 버전 폴더가 생기면 겹침 비율 재계산
- 실패한 부분은 이전 자료를 그대로 유지함

## 수동 실행
Actions → update-data → Run workflow (steps 칸: all 또는 boundary population hospitals build)

## 파일
- index.html: 화면
- data/config.json: 병원 4곳 좌표, 반경, 종별 색 (병원 추가·이전 시 이 파일만 수정)
- data/*.json, data/*.js: 자동 생성 자료 (직접 수정하지 않음)
- scripts/update.py: 갱신 스크립트
- .github/workflows/update.yml: 자동 실행 설정

## 출처
인구 행정안전부 주민등록 인구 · 병원 건강보험심사평가원 병원정보서비스 · 경계 통계청 SGIS(vuski/admdongkor, CC BY 4.0) · 지도 © OpenStreetMap 기여자
