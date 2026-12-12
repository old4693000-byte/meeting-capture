# Fork 後建立自己的會議留影

如果你只想錄音，請直接使用 [Windows 免安裝版](https://github.com/old4693000-byte/meeting-capture/releases/latest)。這一頁適合想修改按鈕、匯出格式或轉錄流程的人。

## 1. 在自己的 GitHub 建立副本

登入 GitHub，在原專案右上角點 **Fork → Create fork**。保留專案名稱 `meeting-capture`。打開自己的副本，在 **Code → Local → HTTPS** 複製網址。[GitHub 的 Fork 圖解說明](https://docs.github.com/en/pull-requests/how-tos/work-with-forks/fork-a-repo)

在 Windows 準備 [Git for Windows](https://git-scm.com/downloads/win) 及 [64 位元 Python 3.12](https://www.python.org/downloads/windows/)，安裝 Python 時保留 Tcl/Tk。打開 PowerShell，將下面第一行的「你的帳號」換成自己的 GitHub 帳號。

```powershell
git clone https://github.com/你的帳號/meeting-capture.git
cd meeting-capture
git remote add upstream https://github.com/old4693000-byte/meeting-capture.git
git switch -c feature/my-first-change
```

`origin` 指向你自己的副本，`upstream` 指向原專案。

## 2. 準備環境並啟動

在剛剛複製下來的資料夾執行以下指令。第一次安裝套件需要網路，會在專案內建立獨立的 `.venv`。

```powershell
$python = py -3.12 -c "import sys; print(sys.executable)"
powershell -NoProfile -ExecutionPolicy Bypass -File .\Setup.ps1 -PythonPath $python -Transcription
.\Start.cmd
```

若沒有 `py` 指令，可將 `$python` 設為自己的 Python 3.12 完整路徑。只改錄音或介面時可省略 `-Transcription`；完整轉錄另需模型。將免安裝版的 `models/faster-whisper-small` 複製到本專案相同位置，或在「逐字稿」按「選取本機模型」指向解壓後的模型資料夾。程式會從本機讀取檔案。[模型來源](https://huggingface.co/Systran/faster-whisper-small)

## 3. 用示範會議練習

```powershell
.\.venv\Scripts\python.exe -X utf8 -m meeting_capture --demo
powershell -NoProfile -ExecutionPolicy Bypass -File .\Test.ps1
```

第一行在 `meetings/` 建立一場有測試音、截圖和逐字稿的合成會議。在回看頁按「重新整理」即可查看。第二行使用合成資料與模擬裝置執行測試。若只想確認電腦能否找到音訊裝置，可另執行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m meeting_capture --diagnostics
```

## 4. 從想修改的功能找到程式

| 想改的地方 | 從這個檔案開始 |
| --- | --- |
| 視窗、按鈕、播放和轉錄操作 | [meeting_capture/app.py](../meeting_capture/app.py) |
| 雙路收音、回放對齊與中斷復原 | [meeting_capture/audio.py](../meeting_capture/audio.py) |
| 指定視窗、截圖與快捷鍵 | [meeting_capture/screen.py](../meeting_capture/screen.py) |
| 本機語音辨識與繁體轉換 | [meeting_capture/transcribe.py](../meeting_capture/transcribe.py) |
| 摘要、待辦、SRT 匯入及 HTML、Markdown 匯出 | [meeting_capture/notes.py](../meeting_capture/notes.py) |
| 會議資料夾、時間索引與中繼資料 | [meeting_capture/storage.py](../meeting_capture/storage.py) |
| 行為範例與回歸測試 | [tests/test_core.py](../tests/test_core.py) |

例如想做一份不同版面的會議紀錄，可先在 `notes.py` 找 `export_notes`，修改 HTML 的樣式，啟動工具後用前一步的示範會議重新匯出，就能比對前後差異。

## 5. 把修改推回自己的副本

跑完測試，在 PowerShell 檢查這次實際修改的檔案。以下用修改匯出功能為例：

```powershell
git status --short
git diff
git add meeting_capture/notes.py
git commit -m "Adjust meeting notes export"
git push -u origin feature/my-first-change
```

若想將修改回饋給原專案，在 GitHub 自己的副本點 **Compare & pull request**。本專案目前保留授權；要另外散布修改版或發行 ZIP，請先取得作者同意。真實會議、模型、個人設定與開發環境已在 [.gitignore](../.gitignore) 排除。

## 進階：製作自己的免安裝 ZIP

使用有 Tcl/Tk 的 Windows x64 CPython 3.12，先完成 `Setup.ps1`，並把上游 small 模型放到 `models/faster-whisper-small`。在專案根目錄執行下列指令；每次使用新的暫存目錄和 ZIP 名稱。

```powershell
$build = Join-Path $PWD ('build\' + (Get-Date -Format yyyyMMdd-HHmmss))
New-Item -ItemType Directory -Force $build | Out-Null
$deps = Join-Path $build 'deps'
$stage = Join-Path $build 'stage'
$zip = Join-Path $build 'MeetingCapture-portable-win-x64.zip'
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: --no-compile --target $deps -r requirements-transcription.txt msvc-runtime
.\.venv\Scripts\python.exe portable/build.py --deps $deps --stage $stage --output $zip
```

打包工具會核對預期的 small 模型權重，組合指定程式及乾淨的執行環境。解壓到另一個位置，從 `Start.cmd` 開啟，再驗證示範資料與離線轉錄。供人下載的 ZIP 放到 GitHub 的 **Releases → Assets**。請使用新建 ZIP，避免將用過的會議資料夾當成發行包。
