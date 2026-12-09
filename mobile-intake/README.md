# 경진대회 모바일 접수

스마트폰의 Vercel 폼에서 접수하면 겜만툴의 프로젝트 목록에 초안이 추가됩니다. 폼에서 보낸 참고 사진은 데스크톱 프로젝트의 이미지 미리보기에 나타납니다. 발표자가 Generate를 눌러 분석을 시작합니다.

## 첫 설정

1. Supabase 프로젝트의 SQL Editor에서 `setup.sql`을 실행합니다. 이 스크립트가 요청 테이블과 10 MiB 제한을 둔 비공개 사진 버킷을 만듭니다.
2. Vercel에 이 저장소를 연결하고 프로젝트의 Root Directory를 `mobile-intake`으로 지정합니다. Framework Preset은 Other입니다. 배포 주소는 스마트폰에서 로그인 화면 없이 열 수 있어야 합니다.
3. Vercel의 환경 변수에 다음 값을 저장한 뒤 배포합니다.

   | 변수 | 값 |
   |---|---|
   | `SUPABASE_URL` | Supabase 프로젝트의 HTTPS URL (경로 제외) |
   | `SUPABASE_SERVICE_ROLE_KEY` | Supabase 서버용 legacy `service_role` JWT |
   | `MOBILE_INTAKE_SUBMIT_TOKEN` | 24자 이상의 임의 문자열. QR 링크를 받은 사람에게 제출 권한을 줍니다. |
   | `MOBILE_INTAKE_DESKTOP_TOKEN` | 제출 토큰과 다른 24자 이상의 임의 문자열. 데스크톱만 요청 조회·수신 확인에 사용합니다. |

   PowerShell에서 아래 명령을 두 번 실행하면 서로 다른 토큰을 만들 수 있습니다.

   ```powershell
   [Guid]::NewGuid().ToString("N") + [Guid]::NewGuid().ToString("N")
   ```

4. 데스크톱의 저장소 루트 `.env`에 아래 세 변수를 설정합니다. 두 토큰은 Vercel에 설정한 값과 같아야 합니다.

   ```dotenv
   MAINFLOW_MOBILE_INTAKE_URL=https://your-project.vercel.app
   MOBILE_INTAKE_SUBMIT_TOKEN=your-submit-token
   MOBILE_INTAKE_DESKTOP_TOKEN=your-desktop-token
   ```

5. Docker WebUI를 다시 시작합니다.

   ```powershell
   powershell -ExecutionPolicy Bypass -File "tools\start_local_web.ps1"
   ```

## 시연 확인

프로젝트 목록의 **모바일로 요청 받기**를 누릅니다. 스마트폰의 Wi-Fi를 끄고 모바일 데이터로 QR을 열어 PNG/JPG 사진을 첨부하고 전송합니다. 몇 초 후 데스크톱의 프로젝트 목록에 **모바일 요청 · 장르**가 추가됩니다. 선택하면 입력과 참고 사진을 확인할 수 있습니다. 현재 열어 둔 대화는 자동으로 바뀌지 않습니다.

제출한 사진은 데스크톱의 `workspace/.mobile-intake`에 복사됩니다. 가져온 초안은 기존 새 프로젝트와 같이 데스크톱 브라우저에 저장됩니다. 시연이 끝나면 Supabase Storage 화면에서 `mobile-references` 버킷의 사진을 지우고, 필요하면 `mobile_requests` 테이블에서 시연 요청을 정리하세요. 제출 링크를 닫으려면 제출 토큰을 교체하고 Vercel과 데스크톱을 재시작합니다.
