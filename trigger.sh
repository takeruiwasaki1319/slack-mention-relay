#!/bin/zsh
# launchd から5分おきに呼ばれ、GitHub Actions の転送ジョブを起動する
export PATH=/opt/homebrew/bin:/usr/bin:/bin
GH_TOKEN=$(gh auth token -u takeruiwasaki1319) gh workflow run relay.yml -R takeruiwasaki1319/slack-mention-relay && echo "$(date '+%F %T') ok" || echo "$(date '+%F %T') fail"
