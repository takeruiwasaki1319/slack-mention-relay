/**
 * メンション転送（Apps Script版）
 * 監視チャンネルで元木さんへのメンションを拾い、#sns関連 にボットで転送する。
 * Googleのサーバーで5分おきに動くので、Macが寝ていても止まらない。
 *
 * 中身は relay.py と同じ。
 *  - 読みは岩崎さんのユーザートークン（監視チャンネルへのボット招待は不要）
 *  - 投稿はボットトークン（ボットは #sns関連 にだけいる）
 *  - 親投稿は「メンション＋行き先」の2行、本文全文と画像はスレッドに入れる
 *  - 重複は転送先にある自分の投稿（メタデータと元リンク）で判定するので、状態は持たない
 *
 * スクリプトプロパティ（プロジェクトの設定 → スクリプト プロパティ）:
 *  SLACK_USER_TOKEN  xoxp-…
 *  SLACK_BOT_TOKEN   xoxb-…
 *
 * 初回だけ: 関数 setup を選んで「実行」→ 権限を許可（5分おきのトリガーが入る）
 * 確認だけ: 関数 dryRun を実行 → 実行ログに件数が出る（投稿しない）
 */

const CONFIG = {
  WATCH: ['C08NGGT1X2A', 'C0BCVK73BDF', 'C0C68L2T49X', 'C08C32W3SJK'],
  TARGET: 'U0AP56DDKC5',          // Ryoken Motoki
  DEST: 'C0ATK1Q7QFR',            // #sns関連
  NOTIFY: ['U0C23CAM46B', 'U0BR1USSK1T'], // 中村ありささん・上野こうへいさん
  LOOKBACK_MIN: 2880,             // 毎回直近2日を見る（止まっていた分も後から拾う）
  THREAD_SCAN_DAYS: 14,
  CHUNK: 3500,                    // 1投稿あたりの文字数。超えたらスレッド内で分ける
  EVENT_TYPE: 'mention_relay',
};
const PERMALINK_RE = /\/archives\/([CG][A-Z0-9]+)\/p(\d{10})(\d{6})/g;

function props_() { return PropertiesService.getScriptProperties(); }
function userToken_() { return props_().getProperty('SLACK_USER_TOKEN'); }
function botToken_() { return props_().getProperty('SLACK_BOT_TOKEN'); }

function api_(method, params, opt) {
  opt = opt || {};
  const token = opt.token || userToken_();
  params = params || {};
  for (let attempt = 0; attempt < 5; attempt++) {
    let res;
    if (opt.post) {
      res = UrlFetchApp.fetch('https://slack.com/api/' + method, {
        method: 'post', contentType: 'application/json; charset=utf-8',
        headers: { Authorization: 'Bearer ' + token },
        payload: JSON.stringify(params), muteHttpExceptions: true,
      });
    } else {
      const q = Object.keys(params).filter(k => params[k] !== undefined && params[k] !== null)
        .map(k => encodeURIComponent(k) + '=' + encodeURIComponent(params[k])).join('&');
      res = UrlFetchApp.fetch('https://slack.com/api/' + method + (q ? '?' + q : ''), {
        headers: { Authorization: 'Bearer ' + token }, muteHttpExceptions: true,
      });
    }
    if (res.getResponseCode() === 429) {
      Utilities.sleep((Number(res.getHeaders()['Retry-After'] || 5) + 1) * 1000);
      continue;
    }
    const body = JSON.parse(res.getContentText());
    if (!body.ok) {
      if (body.error === 'ratelimited') { Utilities.sleep(5000); continue; }
      throw new Error(method + ': ' + body.error);
    }
    const h = res.getHeaders();
    body._scopes = h['x-oauth-scopes'] || h['X-OAuth-Scopes'] || '';
    return body;
  }
  throw new Error(method + ': rate limited too many times');
}

function paged_(method, params, key) {
  key = key || 'messages';
  const out = [];
  let cursor;
  do {
    const body = api_(method, Object.assign({}, params, { cursor: cursor, limit: 200 }));
    (body[key] || []).forEach(m => out.push(m));
    cursor = (body.response_metadata || {}).next_cursor;
  } while (cursor);
  return out;
}

const userCache_ = {};
function userName_(uid) {
  if (!(uid in userCache_)) {
    try {
      const u = api_('users.info', { user: uid }).user;
      const p = u.profile || {};
      userCache_[uid] = p.display_name || p.real_name || u.name || uid;
    } catch (e) {
      userCache_[uid] = uid;
    }
  }
  return userCache_[uid];
}

function authorOf_(msg) {
  if (msg.user) return userName_(msg.user);
  return msg.username || (msg.bot_profile || {}).name || 'bot';
}

/** 転送先で誰にも通知が飛ばないよう、メンション類をただの文字にする */
function defuse_(text) {
  return text
    .replace(/<@([UW][A-Z0-9]+)\|([^>]+)>/g, (_, id, name) => '＠' + name)
    .replace(/<@([UW][A-Z0-9]+)>/g, (_, id) => '＠' + userName_(id))
    .replace(/<!subteam\^[A-Z0-9]+\|@?([^>]+)>/g, (_, n) => '＠' + n)
    .replace(/<!subteam\^[A-Z0-9]+>/g, '＠グループ')
    .replace(/<!(here|channel|everyone)(\|[^>]*)?>/g, (_, n) => '＠' + n);
}

/** 本文を全文で、長ければ行の切れ目で複数に分けて返す。コードブロックがまたいだら閉じて開き直す */
function bodyChunks_(text) {
  text = defuse_(text || '').trim() || '（本文なし）';
  const lines = [];
  text.split('\n').forEach(line => {
    while (line.length > CONFIG.CHUNK) { lines.push(line.slice(0, CONFIG.CHUNK)); line = line.slice(CONFIG.CHUNK); }
    lines.push(line);
  });
  const chunks = [];
  let cur = [], len = 0;
  lines.forEach(line => {
    if (cur.length && len + line.length > CONFIG.CHUNK) { chunks.push(cur); cur = []; len = 0; }
    cur.push(line); len += line.length + 1;
  });
  chunks.push(cur);
  const out = [];
  let inside = false;
  chunks.forEach(c => {
    const body = c.join('\n');
    const head = inside ? '```\n' : '';
    if ((body.match(/```/g) || []).length % 2) inside = !inside;
    out.push(head + body + (inside ? '\n```' : ''));
  });
  return out;
}

function mentionsTarget_(msg) { return (msg.text || '').indexOf('<@' + CONFIG.TARGET) >= 0; }

function collect_(since) {
  const oldestParent = Date.now() / 1000 - CONFIG.THREAD_SCAN_DAYS * 86400;
  const found = {};
  let readable = 0;
  CONFIG.WATCH.forEach(ch => {
    let history;
    try {
      history = paged_('conversations.history', { channel: ch, oldest: oldestParent.toFixed(6) });
    } catch (e) {
      console.log('skip ' + ch + ': ' + e.message);
      return;
    }
    readable++;
    history.forEach(msg => {
      if (msg.subtype === 'channel_join' || msg.subtype === 'channel_leave') return;
      if (Number(msg.ts) >= since && mentionsTarget_(msg)) found[ch + ':' + msg.ts] = [ch, msg];
      if (msg.reply_count && Number(msg.latest_reply || 0) >= since) {
        paged_('conversations.replies', { channel: ch, ts: msg.ts, oldest: since.toFixed(6) }).forEach(rep => {
          if (rep.ts === msg.ts) return;
          if (Number(rep.ts) >= since && mentionsTarget_(rep)) found[ch + ':' + rep.ts] = [ch, rep];
        });
      }
    });
  });
  if (readable === 0) throw new Error('どの監視チャンネルも読めなかった');
  return Object.keys(found).map(k => found[k]).sort((a, b) => Number(a[1].ts) - Number(b[1].ts));
}

function alreadyRelayed_(since, me) {
  const done = {};
  paged_('conversations.history', {
    channel: CONFIG.DEST, oldest: (since - 86400).toFixed(6), include_all_metadata: 'true',
  }).forEach(msg => {
    if (msg.user !== me) return;
    const meta = msg.metadata || {};
    if (meta.event_type === CONFIG.EVENT_TYPE) {
      const p = meta.event_payload || {};
      done[p.channel + ':' + p.ts] = true;
    }
    let m;
    PERMALINK_RE.lastIndex = 0;
    while ((m = PERMALINK_RE.exec(msg.text || '')) !== null) done[m[1] + ':' + m[2] + '.' + m[3]] = true;
  });
  return done;
}

function build_(ch, msg) {
  const link = api_('chat.getPermalink', { channel: ch, message_ts: msg.ts }).permalink;
  const head = CONFIG.NOTIFY.map(u => '<@' + u + '>').join(' ');
  const where = '<#' + ch + '>' + (msg.thread_ts && msg.thread_ts !== msg.ts ? '（スレッド）' : '');
  let parent = head + ' *' + userName_(CONFIG.TARGET) + 'さんへのメンション*\n' +
    where + ' ｜ ' + authorOf_(msg) + ' ｜ <' + link + '|元の投稿を開く>';
  const n = (msg.files || []).length;
  if (n) parent += ' ｜ 📎添付' + n + '件';
  return { parent: parent, body: bodyChunks_(msg.text) };
}

/** 元の投稿の画像・ファイルを転送先スレッドに上げ直す。上げられなければファイル名だけ書く */
function relayFiles_(msg, threadTs) {
  const failed = [];
  (msg.files || []).forEach(f => {
    const name = f.name || f.title || 'file';
    try {
      const url = f.url_private_download || f.url_private;
      if (!url || (f.size || 0) > 45 * 1024 * 1024) throw new Error('too large or no url');
      const res = UrlFetchApp.fetch(url, { headers: { Authorization: 'Bearer ' + userToken_() }, muteHttpExceptions: true });
      const type = String(res.getHeaders()['Content-Type'] || '');
      if (res.getResponseCode() !== 200 || type.indexOf('text/html') >= 0) throw new Error('download failed');
      const bytes = res.getContent();
      const up = api_('files.getUploadURLExternal', { filename: name, length: bytes.length }, { token: botToken_() });
      UrlFetchApp.fetch(up.upload_url, { method: 'post', payload: bytes, contentType: 'application/octet-stream' });
      api_('files.completeUploadExternal', {
        files: [{ id: up.file_id, title: f.title || name }], channel_id: CONFIG.DEST, thread_ts: threadTs,
      }, { post: true, token: botToken_() });
    } catch (e) {
      console.log('file skip: ' + e.message);
      failed.push(name);
    }
    Utilities.sleep(1200);
  });
  if (failed.length) {
    api_('chat.postMessage', {
      channel: CONFIG.DEST, thread_ts: threadTs, text: '📎 添付ファイル（転送できなかったもの）: ' + failed.join('、'),
    }, { post: true, token: botToken_() });
  }
}

function relay_(dry) {
  if (!userToken_() || !botToken_()) throw new Error('スクリプトプロパティに SLACK_USER_TOKEN と SLACK_BOT_TOKEN を入れてください');
  // 5分おきのトリガーが重ならないように
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) { console.log('前回の実行がまだ動いているので飛ばす'); return; }
  try {
    const me = api_('auth.test', {}, { token: botToken_() }).user_id;
    const since = Date.now() / 1000 - CONFIG.LOOKBACK_MIN * 60;
    const candidates = collect_(since);
    const done = alreadyRelayed_(since, me);
    const todo = candidates.filter(([ch, m]) => !done[ch + ':' + m.ts]);
    console.log('candidates=' + candidates.length + ' already=' + (candidates.length - todo.length) + ' new=' + todo.length);
    todo.forEach(([ch, msg]) => {
      const b = build_(ch, msg);
      if (dry) { console.log('would post: ' + ch + ' ' + msg.ts + ' files=' + (msg.files || []).length); return; }
      const res = api_('chat.postMessage', {
        channel: CONFIG.DEST, text: b.parent, unfurl_links: false, unfurl_media: false,
        metadata: { event_type: CONFIG.EVENT_TYPE, event_payload: { channel: ch, ts: msg.ts } },
      }, { post: true, token: botToken_() });
      Utilities.sleep(1200);
      b.body.forEach(chunk => {
        api_('chat.postMessage', {
          channel: CONFIG.DEST, thread_ts: res.ts, text: chunk, unfurl_links: false, unfurl_media: false,
        }, { post: true, token: botToken_() });
        Utilities.sleep(1200);
      });
      relayFiles_(msg, res.ts);
    });
  } finally {
    lock.releaseLock();
  }
}

/** トリガーから呼ばれる本体 */
function run() { relay_(false); }

/** 投稿せずに件数だけ確認する */
function dryRun() {
  const user = api_('auth.test', {});
  const bot = api_('auth.test', {}, { token: botToken_() });
  console.log('user=' + user.user + ' bot=' + bot.user +
    ' files:read=' + (user._scopes.indexOf('files:read') >= 0) + ' files:write=' + (bot._scopes.indexOf('files:write') >= 0));
  relay_(true);
}

/** 初回だけ実行: 5分おきのトリガーを入れ直す */
function setup() {
  ScriptApp.getProjectTriggers().filter(t => t.getHandlerFunction() === 'run').forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('run').timeBased().everyMinutes(5).create();
  dryRun();
  console.log('5分おきのトリガーを設定しました');
}
