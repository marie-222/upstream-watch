# upstream-watch

自分でパッケージしているソフトの upstream に、新しい版が出たかを毎朝確認するための一覧。

- `watch.yaml` が監視対象の一覧。`have` に、自分が上げ終えた版を書く。
- 毎朝（5:00 JST ごろ）、claude.ai のクラウド routine が `watch.yaml` を読み、`have` より新しい版があればスマホに通知する。
- クラウド側は GitHub に繋がらず、`raw.githubusercontent.com` だけが使える。そのため、版を読めるファイル（日付つきのチェンジログなど）がある対象だけが監視できる。タグしか手がかりがない対象は監視できない。
- このリポジトリは公開で、中身は「監視しているプロジェクトと版番号」だけ。

## GitHub のリリースを読みたいとき

github.com と api.github.com は routine から読めない（このセッションに結びついたリポジトリ以外は 403）。代わりに `https://ungh.cc/repos/<owner>/<repo>/releases/latest` が、リリースの名前・タグ・公開日・リリースノート（markdown）を JSON で返す。ungh.cc はクラウド環境の「許可ドメイン」に入れてある前提（Default 環境）。リリースの本文（markdown）が、リンクだけのプロジェクトもある（curl がそう）。その場合は、タグ名から `RELEASE-NOTES` などのファイルの raw URL を作って読む。第三者のサービスなので、止まったら取得失敗の通知になる。

## 版を読める元がないとき

本体のリポジトリに、リリース済みの版を読めるファイルがない対象は、Homebrew の formula（`raw.githubusercontent.com/Homebrew/homebrew-core/master/Formula/<頭文字>/<名前>.rb` の `url` の行）の版で代用できる。リリースから数時間で更新される。日付は取れない（`pattern` のグループ1だけ）。メインラインがリリース前の版を持つ対象（例: rustls は main が `0.24.0-dev.*`）は、リリース用のブランチ（`rel-0.23`）の `Cargo.toml` を読む。

## ローカルで LLM なしに確かめる（check.py）

`./check.py` が、`watch.yaml` の全項目を並列で取得し、`pattern` で最新の版を取り、`have` と比べる。23 項目で約 2 秒。ルールは上の説明と同じ（1 行ずつ照合、`skip`、複数なら最も新しい版）。

```
./check.py            # 全項目の表（NEW が新しい版あり、ERROR が取得・照合の失敗）
./check.py --new      # 新しいものとエラーだけ。notes を添える（これを人か LLM が読む）
./check.py --json     # JSON（スクリプト向け）
./check.py kitty rbw  # 名前を指定
```

取得元: `watch.yaml` の `source` は、クラウドの routine と共用なので `ungh.cc` などの URL で書いてある。`check.py` は、`https://ungh.cc/repos/<owner>/<repo>/releases/latest` と `https://github.com/<owner>/<repo>/tags.atom` だけを、GitHub の API の呼び出し（1. `.env` か環境変数の `GITHUB_TOKEN`：権限なしの細粒度トークン（公開情報の読み取りだけ）で、1 時間に 5000 回、`gh` のログイン不要。2. `gh api`（ログイン済みなら。ただし非公開リポジトリも読める強い権限のトークンなので、2 番手）。3. 認証なしの HTTP（1 時間に 60 回）。1 回の実行で 15 回ほど）の呼び出しに置き換え、応答を元の形に整えるので、`pattern` はそのまま効く。トークンが失敗したら `gh` に、`gh` が失敗したら HTTP に、API が答えないときは元の URL に戻る（標準エラーに `note:` を出す）。

終了コード: 0 = 新しい版なし、10 = 新しい版あり、2 = 取得・照合の失敗がある（10 より優先）。システムの Python（`/usr/bin/python3`、PyYAML 入り）で動く。
判定までは機械的に済むので、LLM が要るのは `--new` に出た項目の変更内容（`notes` の観点）を読むときだけ。

### 毎日の自動実行と通知（systemd のユーザータイマー）

```
./install-timer.sh                 # systemd/ のユニットをリンクして有効にする（毎日 07:00 + 最大 10 分のずらし。Persistent=true で、寝ていた日は起きたときに実行）
./check.py --last                  # 直近の実行結果（新しい版は notes つき）
./check.py --history [N]           # これまでに見つけた更新の履歴（見つけた日時、have → latest）
journalctl --user -u upstream-watch.service
```

- `check.py --daily` が実行して、`${XDG_STATE_HOME:-~/.local/state}/upstream-watch/` に状態（`state.json`）と履歴（`history.jsonl`）を残し、**初めて見つけた版だけ**を `notify-send`（COSMIC のデスクトップ通知）で知らせる。同じ版を毎日は通知しない。
- 取得の失敗は、2 回続けて失敗した日に 1 度だけ（緊急で）通知する。1 回だけの失敗は、ほぼ回線の都合なので静かに数える。
- 履歴は `have` を上げたあとも残る。「見つけて、対応した更新」の一覧として読める。
- クラウド routine（スマホ通知）は、これとは別に動いている。

## 項目を足す

`watch.yaml` の `watch:` に 1 件足す。`pattern` は、その `source` を 1 行ずつ照合して、版（グループ1）と公開日（グループ2）が取れるものにする。

## .env（ローカルだけ。git に入れない）

`check.py` と同じ場所の `.env` に `GITHUB_TOKEN=github_pat_...` を書く（権限 600、`.gitignore` 済み）。権限のない細粒度トークン（Settings、Developer settings、Fine-grained tokens で、リポジトリは Public repositories、権限は何も付けない）で足りる。
値は公開リポジトリに入れない。漏れても読めるのは公開情報だけだが、GitHub のシークレットスキャンが失効させる。

## watch-local.yaml（ローカルだけが読む）

書式は `watch.yaml` と同じ。クラウドの routine が読めない取得元（`github.com` のタグの Atom フィードなど）でしか版が取れないものを置く。`check.py` は、`watch.yaml` と `watch-local.yaml` の両方を読む（クラウドの routine は `watch.yaml` だけ）。

## 版を上げたとき

新しい版をパッケージし終えたら、該当の項目の `have` を書き換えて push する。

```
git commit -am "kitty の have を 0.50.0 に更新"
git push
```

### ブランチの先頭を追う（リリースのタグが止まっているもの）

上流が長くタグを打たず、master のほうがずっと進んでいるもの（例: `usbmuxd`。リリースは 2020 年の 1.1.1 が最後）は、`https://github.com/<owner>/<repo>/commits/<branch>.atom` を `source` にして、先頭のコミットの日時を「版」として扱う。

```yaml
    source: https://github.com/libimobiledevice/usbmuxd/commits/master.atom
    pattern: '^\s*<updated>(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})Z</updated>'
    have: '2026-11-25T07:48:38'      # 引用符が必要（付けないと YAML が日時として読み、書式がずれて常に NEW になる）
```

- `have` は、パッケージに固定しているコミットの committer date（UTC）。ブランチに新しいコミットが入ると NEW になる。
- 日時は同じ形の文字列なので、`check.py` の版の比較（数字は値、区切りは無視）で、新しいほうが大きくなる。
- コミットの中身は、`notes` に書いた手順どおり、パッケージを更新する前に読む。タグが出たら、タグ追従（`releases/latest`）に切り替える。
