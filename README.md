# MyShogi

定跡を検討しながら覚えるために、定跡から外れた時に（または好きなタイミングで）分岐を検討して指し直せるアプリ。
CPUは、やねうら王のエンジンと任意の定跡ファイルを使って機械的に指し手を決める。
LLM解説ボタンを押すと、必要に応じて探索を加えて解説文を生成する。
ローカルサーバーで動作し、WebブラウザでGUIを表示する。

## 必要なもの

- Windows
- Python 3.10 以上
- やねうら王 NNUE の実行ファイルと、その型に合う評価関数
- LLM解説を使う場合、API キー

定跡ファイルがない場合、CPUの応手はエンジンの評価値のみで決まる。
LLM解説に必要な設定が無くても進行可能。

## 準備

```bat
cd gui
python -m pip install -r requirements.txt
copy local.example.json local.json
copy .env.example .env
```

`gui/.env` にLLMのAPIキーを書く。見本は `gui/.env.example` 。

```
LLM_API_KEY=
```

`gui/local.json` にはエンジンの場所、評価関数のディレクトリ、LLMの接続先、デフォルトのモデル・エフォートを書く。見本は `gui/local.example.json` 。

```json
{
  "engine": "C:\\path\\to\\YaneuraOu.exe",
  "eval": "C:\\path\\to\\eval",
  "llmProvider": "",
  "llmBase": "",
  "llmModel": "",
  "llmEffort": "",
  "llmEffortId": ""
}
```

環境変数 `MYSHOGI_ENGINE` と `MYSHOGI_EVAL` でも、実行ファイルと評価関数を指定できる。`local.json` に値があるときはそれを使う。

経路は `llmProvider` に書く。

- `openai` は `llmBase` の OpenAI 互換チャット API。末尾が `/v1` でなければ `/v1` を足す。例は `https://api.openai.com/v1`、`https://openrouter.ai/api/v1`、`https://api.x.ai/v1`、手元の Ollama なら `http://127.0.0.1:11434/v1`。キーが要らないローカルサーバーでは `LLM_API_KEY` は空でよい。モデル一覧はその URL の `/models`。
- `cursor` は `.env` のキーで Cursor のモデル一覧を使う。このときだけ `python -m pip install cursor-sdk==1.0.32` を別途入れる。`llmBase` は使わない。このパッケージの条件は Anysphere の Terms of Service で、このリポジトリの GPL とは別。
- `llmProvider` が空で `llmBase` があるときも `openai`。
- どちらも空なら、解説の接続は未設定。

画面で選んだモデルとエフォートは `gui/agent.json` に残る。`local.json` の `llmModel` と `llmEffort` はデフォルト値。

解説の指示文は `gui/commentary_prompt.txt` 。モデルには指し手と評価を計算させず、サーバーが渡した事実で書かせる。

## 各自でDLするもの

### やねうら王と評価関数

 [やねうら王の Releases](https://github.com/yaneurao/YaneuraOu/releases) から、Windows 64bit 版を使用。選び方は [インストール手順](https://github.com/yaneurao/YaneuraOu/wiki/%E3%82%84%E3%81%AD%E3%81%86%E3%82%89%E7%8E%8B%E3%81%AE%E3%82%A4%E3%83%B3%E3%82%B9%E3%83%88%E3%83%BC%E3%83%AB%E6%89%8B%E9%A0%86) 。評価関数の型と、実行ファイル名に含まれる型を合わせる。

評価関数は実行ファイルとは別。公開されている例は [水匠5](https://github.com/yaneurao/YaneuraOu/releases/tag/suisho5) で、標準 NNUE（`NNUE_halfKP256`）です。`Suisho5.7z` を展開すると `nn.bin` がある。任意のフォルダに置き、そのフォルダを `local.json` の `eval` に書く。実行ファイルのパスを `engine` に書く。

### そのまま置ける定跡ファイル

やねうら王形式の `.db` は、展開して次のパスへ置く。

| 置く場所 | 入手元 |
| --- | --- |
| `books/yaneura-petabook-20250505c/user_book1.db` | [新ペタショック定跡](https://github.com/yaneurao/YaneuraOu/releases/tag/new_petabook233) の `new_petabook_20250505c.7z`。MIT。展開した定跡をこのファイル名で置く |
| `books/yaneura-standard-2017/standard_book.db` | [定跡詰め合わせ](https://github.com/yaneurao/YaneuraOu/releases/tag/v4.73_book) の `standard_book.zip` |
| `books/yaneura-book1-2016/yaneura_book1.db` | 同じ詰め合わせの `yaneura_book1_V101.zip` |
| `books/yaneura-book3-2016/yaneura_book3.db` | 同じ詰め合わせの `yaneura_book3.zip` |

### 変換が要る定跡

技巧の定跡はバイナリなので、同梱のスクリプトでやねうら王形式にする。

技巧2 は [gikou2_win.zip](https://github.com/gikou-official/Gikou/releases/tag/v2.0.2) 。GPL v3。`book.bin` を `books/gikou2-2017/book.bin` に、`戦型別定跡ファイル` フォルダを `books/gikou2-2017/戦型別定跡ファイル/` に置いてから、プロジェクトのルートで次の変換スクリプトを実行する。

```bat
python books/convert_gikou.py
python books/convert_gikou.py --styles
```

将棋DBを定跡ファイルにする場合、 [shogidb2/joseki](https://github.com/shogidb2/joseki) を `books/shogidb2-joseki` に clone してから、ルートで次の変換スクリプトを実行。

```bat
python books/convert_article.py --all
```

変換スクリプトはやねうら王を起動しない。置いた定跡も、変換した定跡も、ファイルに書いてある評価値はそのまま残る。手の順位は、その局面を初めて比べるときに `local.json` のやねうら王で読み、`books/engine_scores.db` に別に書く。

## 探索

### 応手

強さは「最善」「中」「弱」。点数は手番側で、100点が歩1枚程度。幅の中の一番低い手を指し、幅の中に手が無ければ最善を指す。解説の探索は強さで変えない。

定跡がある局面は、その手を1手あたり0.5秒で読み、同じ局面では読み直さない。最善は一番高い手。中はそこから200点、弱は1200点以内。

定跡が無い局面は、最善が2秒・1本。中は1.5秒・4本で300点、弱は1秒・8本で1200点以内。

### 分岐予想

自分の手番で出す。いまの局面と、棋譜を戻した自分の手番が対象で、相手の手番では出さない。候補は4つまで。定跡の手を上の評価値順に取り、足りなければ2秒の読みで埋める。続きが4手未満の候補は、2秒・1本で先を足す。末尾が取り・成り・王手なら、もう1回まで足す。4手以上続く定跡は、その手順を辿る。予想を出した局面で指した手は、その手ではもう分岐で止まらない。

### LLMの探索深度

応手と分岐予想とは別で、解説を作る直前の先渡しと、モデルが追加で道具を呼べる回数にだけ使う。秒数は本線1本あたり0.5秒。初期値は2。深度2以上は、候補1本分の0.5秒を本線から分け、本線の受けを間違えた変化の確認に使う。受けの局面が無いときは、その0.5秒を本線に戻す。

| 深度 | 本線 | 読み筋 | 本線の秒 | 受け | 道具 |
| --- | --- | --- | --- | --- | --- |
| 1 | 2本 | 4手 | 1秒 | なし | 4回 |
| 2 | 2本 | 8手 | 1秒 | 0.5秒 | 6回 |
| 3 | 3本 | 12手 | 1.5秒 | 0.5秒 | 8回 |
| 4 | 5本 | 16手 | 2.5秒 | 0.5秒 | 10回 |
| 5 | 7本 | 16手 | 3.5秒 | 0.5秒 | 12回 |

## 起動

 `MyShogi.bat` を起動。ブラウザが `http://127.0.0.1:8765/` を開く。画面を閉じるとサーバーとエンジンを終了させる。空きメモリが足りないときはエンジンを起動せず、画面のボタンから起動できる。起動するまで、定跡の外の応手はしない。

## ライセンス
GPL-3.0-only
Copyright (C) 2026 Kodama Totsuka
http://aramugi.com
全文はリポジトリ直下の `LICENSE` 。
 [python-shogi 1.1.1](https://github.com/gunyarakun/python-shogi)（Tasuku SUENAGA）を動作に組み込んでいるため、本プログラムはGPL-3.0-only を継承する。
本プログラムを改変・公開する場合もGPL-3.0-onlyに従ってください。
