> **2026-12-07〜 本番は Apps Script 版（apps_script/Code.gs）**。iwasaki@trusthub.jp の Apps Script「mention-relay メンション転送」が5分おきに動く（Macのスリープ・GitHubの間引きと無関係）。
> GitHub Actions は手動実行（workflow_dispatch）だけ残し、定期実行と Mac の launchd は止めた。両方動かすと二重投稿の恐れがあるので、同時に動かさないこと。

# slack-mention-relay

監視チャンネルで特定ユーザーへのメンション（スレッド返信を含む）を拾い、転送先チャンネルに通知先ユーザーへのメンション付きで流す。

- 岩崎さんのMacの launchd（`com.takeru.mention-relay`・実体は `~/mention-relay/trigger.sh`。デスクトップ配下はlaunchdから読めない）が5分おきに Actions を手動実行で起動し、Macが寝ている間は GitHub の定期実行（数時間おきに間引かれる）が拾う
- 毎回直近2日を見る。重複は転送先の自分の投稿（メタデータ・元リンク）で除外
- 転送文の中のメンションは文字に変えるので、元の宛先に二重通知は飛ばない
- チャンネル・ユーザーの指定は Actions の Variables、トークンは Secrets

## 設定
| 種類 | 名前 | 中身 |
|---|---|---|
| Secret | `SLACK_USER_TOKEN` | `xoxp-…`（監視チャンネルを本人の権限で読む。監視チャンネルへの招待不要） |
| Secret | `SLACK_BOT_TOKEN` | `xoxb-…`（転送先にボット名義で投稿する） |
| Variable | `WATCH_CHANNELS` | 監視チャンネルID（カンマ区切り） |
| Variable | `TARGET_USER` | メンションを拾う相手のユーザーID |
| Variable | `DEST_CHANNEL` | 転送先チャンネルID |
| Variable | `NOTIFY_USERS` | 転送時にメンションするユーザーID（カンマ区切り） |

ボットは転送先チャンネルにだけ招待する。監視チャンネルには招待しない（招待するとチャンネルに表示が出る）。
Slackアプリは `slack-app-manifest.yml` から作る。
