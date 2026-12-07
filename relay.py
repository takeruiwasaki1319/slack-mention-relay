#!/usr/bin/env python3
"""監視チャンネルで特定ユーザーへのメンションを拾い、別チャンネルへ横流しする。

標準ライブラリだけで動く。GitHub Actions から10分おきに呼ばれる想定。
重複は転送先チャンネルに付けたメッセージメタデータで判定するので、状態ファイルは持たない。

環境変数:
  SLACK_USER_TOKEN  xoxp- のユーザートークン。監視チャンネルの読み取りに使う（本人の権限なので監視チャンネルへの招待は不要）
  SLACK_BOT_TOKEN   xoxb- のボットトークン。転送先への投稿に使う（ボットは転送先チャンネルにだけ招待する）
                    片方しか無いときは、あるほうで読みも投稿もする
  WATCH_CHANNELS    監視するチャンネルIDをカンマ区切り
  TARGET_USER       メンションを拾う相手のユーザーID
  DEST_CHANNEL      転送先チャンネルID
  NOTIFY_USERS      転送時にメンションするユーザーIDをカンマ区切り
  LOOKBACK_MIN      何分前までの投稿を拾うか（既定 2880＝2日。GitHubの定期実行は数時間あくことがあるので長めに）
  THREAD_SCAN_DAYS  親投稿が何日前までのスレッドの返信を拾うか（既定 14）
  DRY_RUN           1 なら投稿せず内容を表示するだけ（ローカル確認用）

ログに投稿本文は出さない（公開リポジトリのActionsログに残るため）。
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://slack.com/api/"
EVENT_TYPE = "mention_relay"
EXCERPT_MAX = 3500  # 1投稿あたりの文字数。超えたらスレッド内で分けて全文を入れる
PERMALINK_RE = re.compile(r"/archives/([CG][A-Z0-9]+)/p(\d{10})(\d{6})")

USER_TOKEN = os.environ.get("SLACK_USER_TOKEN", "")
BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "")
READ_TOKEN = USER_TOKEN or BOT_TOKEN
POST_TOKEN = BOT_TOKEN or USER_TOKEN
WATCH = [c.strip() for c in os.environ.get("WATCH_CHANNELS", "").split(",") if c.strip()]
TARGET = os.environ.get("TARGET_USER", "").strip()
DEST = os.environ.get("DEST_CHANNEL", "").strip()
NOTIFY = [u.strip() for u in os.environ.get("NOTIFY_USERS", "").split(",") if u.strip()]
LOOKBACK_MIN = int(os.environ.get("LOOKBACK_MIN", "2880"))
THREAD_SCAN_DAYS = int(os.environ.get("THREAD_SCAN_DAYS", "14"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"
ONLY = os.environ.get("ONLY", "").strip()  # "チャンネルID:ts" を渡すと、その1件だけを転送済みでも出し直す（テスト用）


def api(method, params=None, post=False, token=None):
    params = {k: v for k, v in (params or {}).items() if v is not None}
    headers = {"Authorization": f"Bearer {token or READ_TOKEN}"}
    for attempt in range(5):
        if post:
            data = json.dumps(params).encode()
            req = urllib.request.Request(API + method, data=data, headers={
                **headers, "Content-Type": "application/json; charset=utf-8"})
        else:
            req = urllib.request.Request(
                API + method + "?" + urllib.parse.urlencode(params), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = json.loads(r.read().decode())
                body["_scopes"] = r.headers.get("x-oauth-scopes") or ""
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(int(e.headers.get("Retry-After", "5")) + 1)
                continue
            raise
        if not body.get("ok"):
            if body.get("error") == "ratelimited":
                time.sleep(5)
                continue
            raise RuntimeError(f"{method}: {body.get('error')}")
        return body
    raise RuntimeError(f"{method}: rate limited too many times")


def paged(method, params, key="messages"):
    cursor = None
    while True:
        body = api(method, {**params, "cursor": cursor, "limit": 200})
        yield from body.get(key, [])
        cursor = (body.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return


def mentions_target(msg):
    return f"<@{TARGET}" in (msg.get("text") or "")


_user_cache = {}


def user_name(uid):
    if uid not in _user_cache:
        try:
            u = api("users.info", {"user": uid})["user"]
            p = u.get("profile") or {}
            _user_cache[uid] = p.get("display_name") or p.get("real_name") or u.get("name") or uid
        except RuntimeError:
            _user_cache[uid] = uid
    return _user_cache[uid]


def author_of(msg):
    if msg.get("user"):
        return user_name(msg["user"])
    return msg.get("username") or (msg.get("bot_profile") or {}).get("name") or "bot"


def defuse(text):
    """転送先で誰にも通知が飛ばないよう、メンション類をただの文字にする。"""
    text = re.sub(r"<@([UW][A-Z0-9]+)\|([^>]+)>", lambda m: "＠" + m.group(2), text)
    text = re.sub(r"<@([UW][A-Z0-9]+)>", lambda m: "＠" + user_name(m.group(1)), text)
    text = re.sub(r"<!subteam\^[A-Z0-9]+\|@?([^>]+)>", lambda m: "＠" + m.group(1), text)
    text = re.sub(r"<!subteam\^[A-Z0-9]+>", "＠グループ", text)
    text = re.sub(r"<!(here|channel|everyone)(\|[^>]*)?>", lambda m: "＠" + m.group(1), text)
    return text


def body_chunks(text):
    """スレッドに入れる本文を全文で返す。転送先の人が元チャンネルを開けないことがあるので切らない。
    メンションだけ無効化して元の書式は残し、長いときは行の切れ目で複数の投稿に分ける。"""
    text = defuse(text).strip() or "（本文なし）"
    lines = []
    for line in text.split("\n"):  # 1行だけで長すぎるときは強制的に切る
        while len(line) > EXCERPT_MAX:
            lines.append(line[:EXCERPT_MAX])
            line = line[EXCERPT_MAX:]
        lines.append(line)
    chunks, cur = [], []
    for line in lines:
        if cur and sum(len(x) + 1 for x in cur) + len(line) > EXCERPT_MAX:
            chunks.append(cur)
            cur = []
        cur.append(line)
    chunks.append(cur)
    # コードブロックが投稿をまたいだら、それぞれの投稿で閉じて開き直す
    out, inside = [], False
    for c in chunks:
        body = "\n".join(c)
        head = "```\n" if inside else ""
        if body.count("```") % 2:
            inside = not inside
        out.append(head + body + ("\n```" if inside else ""))
    return out


def relay_files(msg, thread_ts):
    """元の投稿の画像・ファイルを転送先スレッドに上げ直す。
    読みはユーザートークン（files:read）、上げるのはボット（files:write）。権限がなければファイル名だけ書く。"""
    failed = []
    for f in msg.get("files") or []:
        name = f.get("name") or f.get("title") or "file"
        url = f.get("url_private_download") or f.get("url_private")
        try:
            if not url or (f.get("size") or 0) > 100 * 1024 * 1024:
                raise RuntimeError("too large or no url")
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {READ_TOKEN}"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
                if "text/html" in (r.headers.get("Content-Type") or ""):
                    raise RuntimeError("no files:read")
            up = api("files.getUploadURLExternal", {"filename": name, "length": len(data)}, token=POST_TOKEN)
            urllib.request.urlopen(urllib.request.Request(up["upload_url"], data=data, method="POST"), timeout=120).read()
            api("files.completeUploadExternal", {
                "files": [{"id": up["file_id"], "title": f.get("title") or name}],
                "channel_id": DEST, "thread_ts": thread_ts}, post=True, token=POST_TOKEN)
        except Exception as e:  # noqa: BLE001  ファイルが上げられなくても本文の転送は止めない
            print(f"file skip: {type(e).__name__} {str(e)[:80]}")
            failed.append(name)
        time.sleep(1.2)
    if failed:
        api("chat.postMessage", {"channel": DEST, "thread_ts": thread_ts,
                                 "text": "📎 添付ファイル（転送できなかったもの）: " + "、".join(failed)},
            post=True, token=POST_TOKEN)


def collect(since):
    oldest_parent = time.time() - THREAD_SCAN_DAYS * 86400
    found = []
    readable = 0
    for ch in WATCH:
        try:
            history = list(paged("conversations.history", {"channel": ch, "oldest": f"{oldest_parent:.6f}"}))
        except RuntimeError as e:
            print(f"skip {ch}: {e}")
            continue
        readable += 1
        for msg in history:
            if msg.get("subtype") in ("channel_join", "channel_leave"):
                continue
            if float(msg["ts"]) >= since and mentions_target(msg):
                found.append((ch, msg))
            if msg.get("reply_count") and float(msg.get("latest_reply", "0")) >= since:
                for rep in paged("conversations.replies",
                                 {"channel": ch, "ts": msg["ts"], "oldest": f"{since:.6f}"}):
                    if rep["ts"] == msg["ts"]:
                        continue
                    if float(rep["ts"]) >= since and mentions_target(rep):
                        found.append((ch, rep))
    if WATCH and readable == 0:
        sys.exit("どの監視チャンネルも読めなかった")
    uniq = {(ch, m["ts"]): (ch, m) for ch, m in found}
    return sorted(uniq.values(), key=lambda x: float(x[1]["ts"]))


def already_relayed(since, me):
    done = set()
    oldest = since - 86400
    for msg in paged("conversations.history",
                     {"channel": DEST, "oldest": f"{oldest:.6f}", "include_all_metadata": "true"}):
        if msg.get("user") != me:
            continue
        meta = msg.get("metadata") or {}
        if meta.get("event_type") == EVENT_TYPE:
            p = meta.get("event_payload") or {}
            done.add((p.get("channel"), p.get("ts")))
        for ch, sec, frac in PERMALINK_RE.findall(msg.get("text") or ""):
            done.add((ch, f"{sec}.{frac}"))
    return done


def build(ch, msg):
    link = api("chat.getPermalink", {"channel": ch, "message_ts": msg["ts"]})["permalink"]
    head = " ".join(f"<@{u}>" for u in NOTIFY)
    where = f"<#{ch}>" + ("（スレッド）" if msg.get("thread_ts") and msg["thread_ts"] != msg["ts"] else "")
    parent = (f"{head} *{user_name(TARGET)}さんへのメンション*\n"
              f"{where} ｜ {author_of(msg)} ｜ <{link}|元の投稿を開く>")
    n = len(msg.get("files") or [])
    if n:
        parent += f" ｜ 📎添付{n}件"
    return parent, body_chunks(msg.get("text") or "")


def main():
    missing = [k for k, v in {"SLACK_USER_TOKEN or SLACK_BOT_TOKEN": READ_TOKEN, "WATCH_CHANNELS": WATCH,
                              "TARGET_USER": TARGET, "DEST_CHANNEL": DEST}.items() if not v]
    if missing:
        sys.exit("missing env: " + ", ".join(missing))

    auth = api("auth.test", token=POST_TOKEN)
    me = auth["user_id"]
    read_scopes = api("auth.test")["_scopes"]
    # ファイル転送に要る権限があるかだけ出す（トークンそのものは出さない）
    print(f"files:read={'files:read' in read_scopes} files:write={'files:write' in auth['_scopes']}")
    since = time.time() - LOOKBACK_MIN * 60
    candidates = collect(since)
    done = set() if DRY_RUN else already_relayed(since, me)
    todo = [(ch, m) for ch, m in candidates if (ch, m["ts"]) not in done]
    if ONLY:
        todo = [(ch, m) for ch, m in candidates if f"{ch}:{m['ts']}" == ONLY]
    print(f"candidates={len(candidates)} already={len(candidates) - len(todo)} new={len(todo)}")

    for ch, msg in todo:
        parent, body = build(ch, msg)
        if DRY_RUN:
            # Actionsのログは公開なので本文は出さない。手元実行のときだけ全文表示
            print(f"would post: {ch} {msg['ts']} files={len(msg.get('files') or [])} chars={len(msg.get('text') or '')}" if os.environ.get("CI")
                  else f"-----\n{parent}\n  └ スレッド:\n" + "\n  └ 続き:\n".join(body))
            continue
        # 親はメンションと行き先だけの短い1件、本文はそのスレッドに入れる
        res = api("chat.postMessage", {
            "channel": DEST,
            "text": parent,
            "unfurl_links": False,
            "unfurl_media": False,
            "metadata": {"event_type": EVENT_TYPE,
                         "event_payload": {"channel": ch, "ts": msg["ts"]}},
        }, post=True, token=POST_TOKEN)
        time.sleep(1.2)
        for chunk in body:
            api("chat.postMessage", {
                "channel": DEST,
                "thread_ts": res["ts"],
                "text": chunk,
                "unfurl_links": False,
                "unfurl_media": False,
            }, post=True, token=POST_TOKEN)
            time.sleep(1.2)
        relay_files(msg, res["ts"])
    print(f"posted={0 if DRY_RUN else len(todo)}")


if __name__ == "__main__":
    main()
