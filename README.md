# slack-mention-relay

監視チャンネルで特定ユーザーへのメンション（スレッド返信を含む）を拾い、転送先チャンネルに通知先ユーザーへのメンション付きで流す。

- GitHub Actions が10分おきに `relay.py` を実行（直近180分を見る・重複は転送先のメタデータで除外）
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
