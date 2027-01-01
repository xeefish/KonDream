# KonDream · Windows 向け Live2D デスクトップマスコット

[简体中文](README.md) · [English](README.en.md) · **日本語**

**白上フブキ**、**大神ミオ**、**ときのそら**に話しかけると、選択した言語で返事が表示され、日本語の声で読み上げてくれます。もう一度聞きたいときは、吹き出しをクリックしてください。

キャラクターを切り替えると、部屋や声、画面の配色も変わります。衣装はキャラクターごとに保存されるので、次に起動したときも前回選んだ姿で会えます。

Linux ブランチはチャットと Vulkan 音声に対応（[ガイド](docs/linux-voice.md)） · [Windows 版をダウンロード](https://github.com/xeefish/KonDream/releases) · [スクリーンショット一覧](README.md#实机预览) · [不具合を報告](https://github.com/xeefish/KonDream/issues)

| 白上フブキ | 大神ミオ |
| --- | --- |
| ![フブキとの会話](docs/preview/v1.1.0/fubuki-chat.png) | ![ミオとの会話](docs/preview/v1.1.0/mio-chat.png) |

## 日本語表示に切り替える

v1.1.3 から v1.2.0 に更新するには、アプリを終了してバックアップを取り、`KonDream.exe` と同じ階層に空のフォルダーを作成します。その中に差分パッチを展開し、`应用补丁.cmd` を実行してください。

初回は右上の **设置**（設定）を開き、**界面语言**（表示言語）で **日本語** を選びます。表示を確認して **保存** を押すと、音声スタジオにも反映されます。Esc キーで変更を取り消せます。

表示言語は簡体字中国語・英語・日本語から選択でき、次回起動時にも引き継がれます。表示言語を変更しても、会話履歴や記憶の内容は変わりません。保存後のクラウドからの返事は選択した表示言語に切り替わります。音声は引き続き日本語です。

各会話の最新 200 件を端末に保存します。上限を超えても新しいメッセージは保存されます。記憶の上限に達した場合は、確認済みの記憶より先に自動要約を削除します。

## はじめ方

1. v1.2.0 の完全版を新しいフォルダーに展開します。分割版の場合は全ファイルを同じ場所に置き、7-Zip で .zip.001 を開いてください。
2. 書き込み可能なフォルダーに展開し、**KonDream.exe** を起動します。app と runtime は実行ファイルと同じ階層に置いてください。初回はミオとそらの音声モデルを復元するため、少し時間がかかります。
3. **設定** で DeepSeek または Gemini を選び、ご自身の API キーを入力して保存します。会話の内容と関連する文脈は選択したサービスに送信され、利用料がかかる場合があります。音声は端末内で Irodori-TTS が合成します。
4. **キャラ** で相手を選び、左下の **衣装** で着替えます。**履歴** では過去の会話や記憶を確認できます。**音楽** とチャット上部のプレイヤーは連動しています。

Windows 10 / 11 x64 と WebView2 が必要です。3 人とも Rust/CUDA と CPU/INT8 に対応しています。展開後に 18 GiB 以上の空き容量を確保してください。

## ソースから起動する

モデルの重み、Live2D モデル、Python 環境、推論に必要な実行ファイルは別途用意してください。[配置先と起動手順](README.md#从源码运行) および [キャラクター設定](pet_voice/characters.py) を確認し、準備ができたらリポジトリのルートで次のコマンドを実行します。

```powershell
# 初回のみオフライン言語判定ライブラリをインストール
.\.petservice\Scripts\python.exe -m pip install lingua-language-detector==2.1.1 wordfreq==3.1.1 lemminflect==0.2.3

.\.petservice\Scripts\python.exe -m pet_voice.server --chat --open
```

Windows のユニットテストはリポジトリのルートで実行します。

```powershell
.\.petservice\Scripts\python.exe -m unittest discover -s pet_voice -t . -v
```

### Linux / WSL2 のソース起動

`./start.sh` は音声推論を初期化せず、ローカルのブラウザー UI とチャットを起動します。CUDA、PyTorch、pywebview、Windows WebView2 は不要です。Linux x86-64 と Python 3.12 を使用してください。

音声を使う場合は [Vulkan ガイド](docs/linux-voice.md) または [CUDA ガイド](docs/linux-runtime-setup.md) に従ってランタイムと音声素材を準備し、`./start-linux.sh` でサービスを起動します。既定は Vulkan です。`IRODORI_BACKEND=cuda` を指定すると CUDA を利用できます。Linux CUDA の `--tile` は既定で `1024` です。`IRODORI_TILE` に `0`–`65536` の整数を指定すると変更できます。音声サービスは `./start-linux.sh --stop` で停止します。両方の起動方法は既定でポート `8876` を使うため、切り替える前に実行中のサービスを停止してください。

リポジトリのルートで `setup-linux.sh` を実行して `.petservice` を初期化し、`requirements-linux.txt` に固定された依存関係をインストールします。セットアップスクリプトは新しい venv を作成した場合だけ、正規化したプロジェクトパスとランダムな nonce を含む所有権記録を書き込みます。既存の環境は上書きせず、所有権を確認できない環境はクリーンアップ時に保持します。

```bash
export HOME="$PWD/.cache/home" TMPDIR="$PWD/.cache/tmp"
export XDG_CACHE_HOME="$PWD/.cache/xdg" PIP_CACHE_DIR="$PWD/.cache/pip"
export UV_CACHE_DIR="$PWD/.cache/uv" PYTHONPYCACHEPREFIX="$PWD/.cache/pycache"
PYTHON_BIN=python3.12 ./setup-linux.sh
.petservice/bin/python -m pip install --cache-dir "$PIP_CACHE_DIR" -r requirements-linux.txt
./start.sh --no-open --port 8876
./start.sh --port 8876 --open
./stop.sh --port 8876
./test-linux.sh
tools/test_cleanup_linux_cache.sh
./clean-local.sh --dry-run
./clean-local.sh --confirm
```

`PYTHON_BIN` で Python を指定できます。セットアップは venv を作成する前に Python 3.12 かどうかを確認します。`./test-linux.sh` は `pet_voice` のテストを自動検出します。Windows 専用の DPAPI テストは Linux ではスキップされます。`start.sh` は既定でブラウザーを開かず、`--open` で起動を要求できます。ログは `.cache/logs/` に保存されます。

音声モニター TUI には音声対応サービスが必要です。プロジェクト内に環境パスを設定する手動起動コマンドは [CUDA ガイドの TUI セクション](docs/linux-runtime-setup.md#manual-linux-tui) を参照してください。`tools/start_voice_tui.py` は `PET_VOICE_SERVICE_URL` で接続先を選び、単独で起動する Rich monitor は `--port` を使用できます。ブラウザーからの起動にはローカルの Wayland または X11 ソケットと端末が必要です。条件を満たさない場合は、HTTP 409 と手動コマンドが返ります。成功応答（`mode=launch-requested`、`confirmed_open=false`）は起動要求の送信を示し、端末の表示は確認されません。

クリーンアップ前にサービスを停止してください。引数なし、または `--dry-run` の `./clean-local.sh` はプレビューを表示します。`--confirm` を指定すると安全確認を通過した `.cache/{pip,uv,tmp,xdg,pycache,logs}` の内容を削除してから、`.petservice` の所有権を検証します。所有権を確認できない venv は保持され、終了ステータスは 1 になる場合があります。`.cache/home` の対話履歴や設定、その他のプロジェクトデータは保持されます。

## ライセンスとクレジット

KonDream は非公式のファンプロジェクトです。[KonDream 非商用利用許諾契約 1.0](LICENSE) に基づき、非商用での利用・改変・無償再配布が可能です。再配布時には作者名とライセンス全文を残し、改変版には変更点を明記してください。商用利用には xeefish の事前の書面による許可が必要です。過去に MIT ライセンスで許諾された権利は引き続き有効です。

第三者のコード、モデル、キャラクター、画像、音楽にはそれぞれの利用条件が適用されます。[クレジットと第三者ライセンス](README.md#credits) もご確認ください。ライセンスの正文は中国語です。
