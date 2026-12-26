#!/usr/bin/env python3
"""hotmem.py: hot search over the last N days of ALL your agent sessions (Claude Code, Codex, Gemini, any JSONL).

One file, Python stdlib only, SQLite FTS5. No LLM, no network, no server.

  python3 hotmem.py ingest              # (re)index sessions modified in the last 14 days (incremental)
  python3 hotmem.py search "my query"   # best sessions first: path, date, snippet
  python3 hotmem.py hook                # Claude Code UserPromptSubmit hook: injects top hits on first prompt
  python3 hotmem.py stats               # what is indexed and how fresh
  python3 hotmem.py coverage            # sessions on disk vs in the index, per agent: is silence real?

Options: ingest --budget SECONDS (stop cleanly, continue next run) | search --all (no demotion of automated runs)
         coverage --json, --ignore NAME[,NAME]
Exit codes: 0 found / done / covered, 1 nothing found or a coverage gap, 2 bad usage,
            3 no readable index, 4 index stale, incomplete or empty, so "nothing found" proves nothing.

Where it looks (edit with env HOTMEM_ROOTS, separated by ':' on mac/linux, ';' on Windows):
  ~/.claude/projects   (Claude Code, also Claude Desktop Code tab)
  ~/.codex/sessions    (Codex CLI / app)
  ~/.gemini/tmp        (Gemini CLI chats)
  + any folder you add, e.g. a Syncthing folder where other machines drop their sessions.

Why no distillation is required: the window is short (14 days), so raw sessions are still searchable
"by hand". Distillation (a few clean sentences per session) improves ranking when you have thousands of
sessions; it is an optional upgrade, not a precondition.

Env: HOTMEM_DB (default ~/.hotmem/hotmem.db), HOTMEM_DAYS (default 14), HOTMEM_ROOTS (extra roots),
     HOTMEM_STALE_HOURS (default 3: an index older than this is reported as stale).
License MIT. github.com/tonydzi
"""
import calendar
import functools
import heapq
import json
import os
import re
import socket
import sqlite3
import sys
import time
import uuid
from pathlib import Path

HOME = Path.home()
DB = Path(os.environ.get('HOTMEM_DB', HOME / '.hotmem' / 'hotmem.db'))


def _env_number(name, default):
    """A typo in a setting must not crash the hook or look like exit code 1, "nothing found"."""
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        print('%s is not a number, using %g' % (name, default), file=sys.stderr)
        return float(default)


DAYS = _env_number('HOTMEM_DAYS', 14)
STALE_HOURS = _env_number('HOTMEM_STALE_HOURS', 3)               # the suggested 2-hour schedule plus an hour of slack
OK, NOTHING, USAGE, NO_INDEX, NOT_CURRENT = 0, 1, 2, 3, 4        # exit codes, see the module docstring
DEFAULT_ROOTS = [
    ('claude', HOME / '.claude' / 'projects'),
    ('codex', HOME / '.codex' / 'sessions'),
    ('gemini', HOME / '.gemini' / 'tmp'),
]
MAX_TEXT = 4000        # one index row holds at most this many characters
MAX_CHUNKS = 10        # a message longer than MAX_TEXT * MAX_CHUNKS is cut there (see README, Honest limits)
INDEX_VERSION = '3'      # bump when parsing or masking changes what is stored, so existing indexes are rebuilt
BATCH_FILES, BATCH_SECONDS = 200, 5.0   # ingest commits this often, so a killed run loses at most one batch
LOCK_TIMEOUT = 1800      # a lock with no heartbeat for this long belongs to a dead run
AUTO_WEIGHT = 0.3        # automated runs repeat the same words every day; rank them below human sessions
# Agents that keep sessions on disk but are not indexed by default. Only `coverage` uses this list.
OTHER_AGENTS = [
    ('grok', '.grok/sessions', r'chat_history\.jsonl', 'jsonl'),
    ('mistral-vibe', '.vibe/logs/session', r'.*\.jsonl', 'jsonl'),
    ('kimi', '.kimi-code/sessions', r'wire\.jsonl', 'jsonl'),
    ('muse', '.local/share/muse/sessions', r'session\.jsonl', 'jsonl'),
    ('zcode', '.zcode/cli/rollout', r'.*\.jsonl', 'jsonl'),
    ('cursor', '.cursor/chats', r'store\.db', 'sqlite'),
    ('hermes', '.hermes', r'state\.db', 'sqlite'),
]
SKIP_ROLES = {'system', 'developer', 'tool'}
NOISE_PREFIXES = ('# AGENTS.md instructions', '<environment_context', '<user_instructions', '<permissions',
                  '<system-reminder', '<command-name>', '<local-command', 'Caveat: The messages below')
# Blocks the harness injects INSIDE a user message. Only closed blocks are cut: an unclosed tag may be a quote.
HARNESS_BLOCK = re.compile(r'<(system-reminder|task-notification|local-command-[\w-]+|user-prompt-submit-hook)\b[^>]*>'
                           r'.*?</\1\s*>', re.S | re.I)
# Opening words of prompts written by schedulers and orchestrators, not typed by a person.
AUTO_PROMPT = re.compile(r'\s*(<scheduled-task|\[(robot|routine|cron|automation|scheduled)\b'
                         r'|You are an? (autonomous |background )?(sub-?)?agent\b'
                         r'|Run the /[\w:-]+ skill now|Follow the instructions in \S.{0,200}? exactly\b)', re.I)


# ---------- secret masking: runs before any text enters the index ----------

SECRET_RE = re.compile(
    r'(\bsk-[A-Za-z0-9_-]{16,}|\b[sr]k_live_[A-Za-z0-9]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}'
    r'|\bglpat-[A-Za-z0-9_-]{16,}|\bnpm_[A-Za-z0-9]{30,}|\bhf_[A-Za-z0-9]{20,}|\bA[KS]IA[0-9A-Z]{16}'
    r'|\bxox[abeprs]-[A-Za-z0-9-]{10,}|\bAIza[0-9A-Za-z_-]{30,}|\b\d{8,10}:AA[A-Za-z0-9_-]{30,}'      # chat bot token
    r'|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}'                                                       # JWT
    r'|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----)', re.S)
# A plain substring test is much cheaper than the regex above, and most messages hold none of these.
SECRET_HINTS = ('sk-', '_live_', 'ghp_', 'gho_', 'ghu_', 'ghs_', 'ghr_', 'github_pat_', 'glpat-', 'npm_', 'hf_', 'AKIA',
                'ASIA', 'xox', 'AIza', ':AA', 'eyJ', 'PRIVATE KEY')
# Between a name and its value: optional quotes, Markdown marks or backslashes (JSON inside a string) around ':' or '='.
_SEP = r'["\'`*\\]*\s*[:=]\**\s*["\'`*\\]*'
# The value. Inside quotes it runs to the closing quote and may hold spaces.
_VALUE = r'(?![`*\\])(?:(?<=")[^"\n]{%d,200}(?=")|(?<=\')[^\'\n]{%d,200}(?=\')|[^\s&"\'<>,;]{%d,})'
_CALL = r'(?![\w.\[\]]*\()'                                                                     # get_password(user)
_WORD = r'(?!(?:true|false|none|null)[)\]}.:`*\\]*(?:[\s&"\'<>,;]|$))' + _CALL                  # not a value
_PLAIN = r'(?!\d{1,9}[)\]}.:`*\\]*(?:[\s&"\'<>,;]|$))' + _WORD                                   # nor a counter: 4000
# Named secrets are masked by their NAME, whatever the value looks like. Each regex keeps group 1.
NAMED_SECRETS = [                                      # (one of these words must be present, regex)
    (('bearer', 'basic'), re.compile(
        r'(?i)(\b(?:Bearer|Basic)\s+)(?=[^\s]*\d)[A-Za-z0-9._~+/-]{12,}=*')),
    (('://',), re.compile(                             # scheme://user:password@host, the user may be empty
        r'(?i)(\b[a-z][a-z0-9+.-]{1,20}://[^\s/:@]{0,80}:)[^\s/@]{3,}(?=@)')),
    (('--',), re.compile(                              # command line flags: --token VALUE
        r'(?i)(--(?:(?:access|auth|bearer)-?token|token|password|passwd|pwd|(?:client-)?secret|api-?key|key|hmac'
        r'|sig|signature)(?:\s+|=)["\']?)(?!-)' + _PLAIN + r'[^\s"\'<>]{6,}')),
    (('pwd', 'passw', 'passcode', 'passphrase', 'пароль'), re.compile(        # may be all digits
        r'(?i)((?:pwd|passw(?:or)?d|passcode|passphrase|пароль)\b' + _SEP + ')'
        + _WORD + _VALUE % (3, 3, 3))),
    (('token', 'secret', 'api', 'hmac', 'private', 'signing', 'encryption'), re.compile(     # also at the end of a
        r'(?i)((?:token|secret'                                                              # word: accessToken
        r'|(?:api|private|signing|encryption|secret)[_-]?(?:access[_-]?)?key|hmac)\b' + _SEP + ')'
        + _PLAIN + _VALUE % (3, 3, 3))),
    (('key', 'sig', 'auth', 'credential'), re.compile(  # vaguer names: only with '=' and a longer value
        r'(?i)(\b(?:(?:api|access|secret|private|signing|client|x-amz|x-goog)[_-])?'
        r'(?:key|sig|signature|auth|credentials?)\b["\']?\s*=\s*["\']?)' + _PLAIN + _VALUE % (8, 8, 8))),
    (('_key', '_pass', '_pat', '_cred', '_auth'), re.compile(                # environment variables: PAYMENTS_KEY=...
        r'(\b[A-Z][A-Z0-9_]*_(?:KEY|PASS|PAT|CREDENTIALS?|AUTH)\s*=\s*["\']?)' + _PLAIN + _VALUE % (6, 6, 6))),
]
LONG_RUN = re.compile(r'[A-Za-z0-9_\-.=/+]{40,}')
UUID_RE = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
GIT_SHA = re.compile(r'[0-9a-f]{40}')


def _looks_random(piece):
    """A key without a known prefix: 20+ letters and digits that switch between digit, lower and upper case at
    40% or more of the neighbouring pairs. File names, dates and camelCase switch less often."""
    kinds = [None if not c.isalnum() else 0 if c.isdigit() else 1 if c.islower() else 2 for c in piece]
    known = [k for k in kinds if k is not None]
    if len(known) < 20 or 0 not in known or len(set(known)) < 2:
        return False
    pairs = [(a, b) for a, b in zip(kinds, kinds[1:]) if a is not None and b is not None]
    return bool(pairs) and sum(a != b for a, b in pairs) >= 0.4 * len(pairs)


def _mask_long(m):
    run = m.group(0)
    if GIT_SHA.fullmatch(run):                               # people search for commit hashes; not a secret
        return run
    pieces = re.split(r'[/.\s]+', UUID_RE.sub(' ', run))      # session ids and paths stay searchable
    return '[secret]' if any(_looks_random(p) for p in pieces) else run


def mask_secrets(text):
    """Replace keys, tokens and passwords with [secret]. Best effort: see docs/secret-masking.md for what it misses."""
    if any(h in text for h in SECRET_HINTS):
        text = SECRET_RE.sub('[secret]', text)
    low = text.lower()
    for hints, rx in NAMED_SECRETS:
        if any(h in low for h in hints):
            text = rx.sub(lambda m: m.group(1) + '[secret]', text)
    return LONG_RUN.sub(_mask_long, text)


def missing_roots():
    """Folders named in HOTMEM_ROOTS that are not there now: a typo, or a drive or sync folder that is offline."""
    return [Path(raw).expanduser() for raw in os.environ.get('HOTMEM_ROOTS', '').split(os.pathsep)
            if raw.strip() and not Path(raw).expanduser().is_dir()]


def roots():
    out = [(n, p) for n, p in DEFAULT_ROOTS if p.is_dir()]
    for raw in os.environ.get('HOTMEM_ROOTS', '').split(os.pathsep):
        if raw.strip() and Path(raw).expanduser().is_dir():
            out.append(('extra', Path(raw).expanduser()))
    return out


def _ensure_db_dir():
    default_dir = HOME / '.hotmem'
    is_default = DB.parent == default_dir
    existed = DB.parent.exists()
    if os.name == 'posix' and is_default and not existed:
        DB.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(DB.parent, 0o700)
    else:
        DB.parent.mkdir(parents=True, exist_ok=True)


def _tighten_db_permissions():
    if os.name != 'posix':
        return
    if not DB.exists():
        fd = os.open(str(DB), os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
    for suffix in ('', '-wal', '-shm', '-journal'):
        p = Path(str(DB) + suffix)
        if p.exists():
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass


def connect():
    _ensure_db_dir()
    con = sqlite3.connect(DB)
    con.executescript('''
    CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL, size INT, source TEXT,
                                     ver TEXT DEFAULT '', auto INT DEFAULT 0);
    CREATE TABLE IF NOT EXISTS rows(rid INTEGER PRIMARY KEY, path TEXT, source TEXT, session TEXT,
                                    role TEXT, ts TEXT, title TEXT);
    CREATE INDEX IF NOT EXISTS ix_rows_path ON rows(path);
    CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(text, tokenize="unicode61 remove_diacritics 2");
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    ''')
    have = {row[1] for row in con.execute('PRAGMA table_info(files)')}
    for col, decl in (('ver', "TEXT DEFAULT ''"), ('auto', 'INT DEFAULT 0')):      # index made by 1.0
        if col not in have:
            con.execute('ALTER TABLE files ADD COLUMN %s %s' % (col, decl))
    return con


# ---------- parsing: pull (role, text, ts, session) out of any session format ----------

def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for it in content:
            if isinstance(it, str):
                parts.append(it)
            elif isinstance(it, dict) and it.get('type') in (None, 'text', 'input_text', 'output_text'):
                parts.append(it.get('text') or '')
        return '\n'.join(p for p in parts if p)
    if isinstance(content, dict):
        return content.get('text') or ''
    return ''


def _msg(o):
    """Return (role, text, ts, session) or None. Knows Claude Code, Codex, Gemini, generic chat JSON."""
    if not isinstance(o, dict):
        return None
    ts = o.get('timestamp') or o.get('ts') or ''
    sid = o.get('sessionId') or o.get('session_id') or ''
    if o.get('type') in ('user', 'assistant') and isinstance(o.get('message'), dict):      # Claude Code
        m = o['message']
        return m.get('role') or o['type'], _text_of(m.get('content')), ts, sid
    if o.get('type') == 'response_item' and isinstance(o.get('payload'), dict):            # Codex rollout
        p = o['payload']
        if p.get('type') == 'message':
            return p.get('role', ''), _text_of(p.get('content')), ts, sid
        return None
    if o.get('type') == 'message' and 'role' in o:                                          # old Codex
        return o.get('role', ''), _text_of(o.get('content')), ts, sid
    if o.get('type') in ('user', 'gemini', 'model') and 'content' in o:                     # Gemini CLI
        return ('user' if o['type'] == 'user' else 'assistant'), _text_of(o.get('content')), ts, sid
    if o.get('role') in ('user', 'assistant', 'model') and ('content' in o or 'text' in o):  # generic
        return o['role'], _text_of(o.get('content', o.get('text'))), ts, sid
    return None


def _iter_objects(path):
    if path.suffix.lower() == '.jsonl':                     # utf-8-sig: a byte order mark must not hide the first message
        with path.open('r', encoding='utf-8-sig', errors='replace') as f:
            for line in f:
                line = line.strip()
                if line.startswith('{'):
                    try:
                        yield json.loads(line)
                    except (ValueError, RecursionError):    # broken or absurdly nested line: skip only this line
                        continue
    else:                                                   # .json: a chat file with a list of messages
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig', errors='replace'))
        except RecursionError as e:
            raise ValueError('nested too deeply') from e
        # A broken file raises: ingest then reports it as unreadable and tries again next time.
        msgs = data.get('messages') if isinstance(data, dict) else data
        if msgs is not None and not isinstance(msgs, list):
            raise ValueError('messages is not a list')
        if isinstance(msgs, list):
            sid = data.get('sessionId', '') if isinstance(data, dict) else ''
            for m in msgs:
                if isinstance(m, dict):
                    m.setdefault('sessionId', sid)
                    yield m


def _chunks(text):
    """Split one long message into rows of at most MAX_TEXT characters, cut at a newline or space so
    words stay whole. Everything past MAX_TEXT * MAX_CHUNKS is dropped."""
    out = []
    while text and len(out) < MAX_CHUNKS:
        if len(text) <= MAX_TEXT:
            out.append(text)
            break
        cut = max(text.rfind('\n', 0, MAX_TEXT + 1), text.rfind(' ', 0, MAX_TEXT + 1))
        if cut < MAX_TEXT // 2:                              # no good break point: hard cut
            cut = MAX_TEXT
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return out


def _plain(value):
    """Text that SQLite can store. Half an emoji (a lone surrogate, left when an agent cuts a string) becomes '?';
    a list or object where a string belongs becomes ''."""
    return str(value).encode('utf-8', 'replace').decode('utf-8') if isinstance(value, (str, int, float)) else ''


def _origin(o):
    """Who started this turn, as recorded by the harness: 'human', 'sdk', 'scheduled', ... or '' when not recorded."""
    origin = o.get('origin')
    kind = origin.get('kind') if isinstance(origin, dict) else origin
    if 'human' in (kind, o.get('turnOrigin')) or o.get('promptSource') in ('typed', 'queued'):
        return 'human'
    return str(o.get('turnOrigin') or kind or '')


def parse_file(path):
    """Read one session file -> {'session', 'title', 'auto', 'rows': [(role, text, ts), ...]}.

    auto is True for runs no person took part in: headless calls, scheduled tasks, orchestrator prompts. One reply
    from a person on top of the opening prompt makes it a human session again."""
    out, title, session = [], '', ''
    first, headless, scheduled, recorded = '', False, False, False
    user_turns = human_turns = 0
    seed_human = False
    for o in _iter_objects(path):
        if isinstance(o, dict) and o.get('type') == 'session_meta':                          # Codex header
            meta = o['payload'] if isinstance(o.get('payload'), dict) else {}
            session = session or _plain(meta.get('id', ''))           # a forked session repeats its parent's header: first wins
            headless = headless or meta.get('originator') == 'codex_exec'
        m = _msg(o)
        if not m:
            continue
        role, text, ts, sid = m[0], _plain(m[1]), _plain(m[2]), _plain(m[3])
        session = session or sid
        if role in SKIP_ROLES or not text or o.get('isMeta'):
            continue
        if role == 'user':
            text = HARNESS_BLOCK.sub(' ', text)
        text = text.strip()
        if not text or text.startswith(NOISE_PREFIXES):       # injected instructions, not the human
            continue
        if role == 'user':
            origin = _origin(o)
            user_turns += 1
            human_turns += origin == 'human'
            recorded = recorded or bool(origin)
            if not first:
                first, seed_human = text, origin == 'human'
                headless = headless or o.get('entrypoint') == 'sdk-cli'
                scheduled = origin == 'scheduled'
        if len(text) < 3:
            continue
        text = mask_secrets(text)                             # mask before splitting: a key cannot straddle a cut
        if role == 'user' and not title and not text.startswith('<'):
            title = text.splitlines()[0][:120]
        for chunk in _chunks(text):
            out.append((role, chunk, ts))
    if not recorded and not headless:                         # older logs do not say who typed: count every user turn
        human_turns, seed_human = user_turns, True
    auto = headless or scheduled or bool(AUTO_PROMPT.match(first))
    if human_turns - int(seed_human) >= 1:
        auto = False
    if not title and first:                                   # e.g. <scheduled-task name="...">
        title = mask_secrets(first).splitlines()[0].strip('<> ')[:120]
    return {'session': session or path.stem, 'title': title, 'auto': auto, 'rows': out}


# ---------- ingest ----------

def _get(con, key):
    row = con.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    return row[0] if row else None


def _put(con, key, value):
    con.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, value))


def _lock_path():
    return Path(str(DB) + '.lock')


def _lock_is_dead(lock):
    """True when the run that made this lock is gone: its process no longer exists, or it has stopped touching the lock."""
    try:
        if time.time() - lock.stat().st_mtime >= LOCK_TIMEOUT:
            return True
        owner = json.loads(lock.read_text(encoding='utf-8'))
        pid, host = int(owner['pid']), owner['host']
    except FileNotFoundError:
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False                                          # lock from 1.0 or half written: wait for the timeout
    if os.name != 'posix' or host != socket.gethostname():    # os.kill(pid, 0) is not a harmless probe on Windows
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


def _take_lock():
    """Create the lock file and return its content, or None when a live ingest holds it."""
    lock = _lock_path()
    token = json.dumps({'pid': os.getpid(), 'host': socket.gethostname(), 'id': uuid.uuid4().hex})
    for _ in range(2):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if not _lock_is_dead(lock):
                return None
            lock.unlink(missing_ok=True)
            continue
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(token)
        return token
    return None


def _release_lock(token):
    lock = _lock_path()
    try:
        if lock.read_text(encoding='utf-8') == token:         # never remove a lock another run has taken over
            lock.unlink()
    except OSError:
        pass


def _walk(root, cutoff, errors):
    """Yield (path, mtime, size) of session-like files under root modified since cutoff. Unreadable folders go to
    errors. Other files are skipped by name, before the slower stat call."""
    def bad(e):
        errors.append(str(e.filename or root))
    for folder, _, names in os.walk(str(root), onerror=bad):
        for name in names:
            if not name.lower().endswith(('.jsonl', '.json', '.jsonl.zst', '.jsonl.gz', '.db')):
                continue
            path = os.path.join(folder, name)
            try:
                st = os.stat(path)
            except FileNotFoundError:                         # deleted while we walk
                continue
            except OSError:
                errors.append(path)
                continue
            if st.st_mtime >= cutoff:
                yield path, st.st_mtime, st.st_size


def _wanted(source, path):
    """Is this a file that ingest reads? In extra folders a .json file counts only when its path says it is a chat."""
    low = path.lower()
    return low.endswith('.jsonl') or (low.endswith('.json') and (source != 'extra' or 'chat' in low))


def ingest(quiet=False, budget=None):
    _ensure_db_dir()                                     # fresh install: the lock lives next to the index
    token = _take_lock()
    if token is None:
        print('another ingest is running, skip')
        return OK
    con = None
    try:
        _tighten_db_permissions()
        con = connect()
        return _ingest(con, quiet, budget)
    finally:
        if con is not None:
            con.close()
        _release_lock(token)


def _ingest(con, quiet, budget):
    """Update the index in small committed steps.

    Each file is replaced inside one transaction, so a killed run never leaves half a session. While files are still
    waiting, meta 'incomplete' says so, and it is removed only at the very end: a run that died half way cannot look
    finished. The next run continues with the files that are left."""
    t0 = time.time()
    cutoff = t0 - DAYS * 86400
    if _get(con, 'index_version') != INDEX_VERSION:      # stored by an older parser: every file must be read again
        if con.execute('SELECT 1 FROM files LIMIT 1').fetchone():
            _put(con, 'compact', '1')
        con.execute("UPDATE files SET ver=''")
        _put(con, 'index_version', INDEX_VERSION)
        _put(con, 'incomplete', '{}')
        con.commit()
    found, errors = {}, []
    for source, root in roots():
        for path, mtime, size in _walk(root, cutoff, errors):
            if _wanted(source, path):
                found.setdefault(path, (source, mtime, size))
    known = {p: (m, s, v) for p, m, s, v in con.execute('SELECT path, mtime, size, ver FROM files')}
    # A folder that is offline or unreadable now is not proof that its sessions were deleted: keep them until they age out.
    offline = tuple(str(p).rstrip(os.sep) + os.sep for p in missing_roots() + errors)
    for key, (mtime, _, ver) in known.items():           # aged out of the window or deleted
        kept = key in errors or key.startswith(offline)
        if key not in found and not (kept and mtime >= cutoff and ver == INDEX_VERSION):
            _drop(con, key)
            con.execute('DELETE FROM files WHERE path=?', (key,))
    todo = [k for k, (_, m, s) in found.items() if known.get(k) != (m, s, INDEX_VERSION)]
    todo.sort(key=lambda k: found[k][1], reverse=True)   # newest first: an interrupted run has read the useful part
    if todo:
        _put(con, 'incomplete', json.dumps({'done': 0, 'total': len(todo)}))
    con.commit()
    done, last_commit, stopped = 0, time.time(), False
    for key in todo:
        if done and budget is not None and time.time() - t0 >= budget:    # always read one file, so runs make progress
            stopped = True
            break
        source, mtime, size = found[key]
        try:
            key.encode('utf-8')                          # a file name that is not valid text cannot be stored
            s = parse_file(Path(key))
        except Exception:                                # one broken or locked file must not stop the others
            errors.append(key)
            if known.get(key, ('', '', INDEX_VERSION))[2] != INDEX_VERSION:
                _drop(con, key)                          # its old rows were masked by older rules: do not keep them
                con.execute('DELETE FROM files WHERE path=?', (key,))
        else:
            _drop(con, key)
            for role, text, ts in s['rows']:
                cur = con.execute('INSERT INTO rows(path, source, session, role, ts, title) VALUES(?,?,?,?,?,?)',
                                  (key, source, s['session'], role, ts, s['title']))
                con.execute('INSERT INTO fts(rowid, text) VALUES(?,?)', (cur.lastrowid, text))
            con.execute('INSERT OR REPLACE INTO files(path, mtime, size, source, ver, auto) VALUES(?,?,?,?,?,?)',
                        (key, mtime, size, source, INDEX_VERSION, int(s['auto'])))
        done += 1
        if done % BATCH_FILES == 0 or time.time() - last_commit >= BATCH_SECONDS:
            _put(con, 'incomplete', json.dumps({'done': done, 'total': len(todo)}))
            con.commit()
            last_commit = time.time()
            try:
                os.utime(str(_lock_path()))              # heartbeat: this run is alive
            except OSError:                              # someone removed the lock file: the data is still fine
                pass
    if stopped:
        _put(con, 'incomplete', json.dumps({'done': done, 'total': len(todo)}))
        con.commit()
        print('stopped at the %gs budget: %d of %d changed files read, newest first. Run ingest again to continue'
              % (budget, done, len(todo)))
        return NOT_CURRENT
    _put(con, 'last_ingest', str(t0))                    # the start: anything written later is not in the index
    _put(con, 'window_days', str(DAYS))
    _put(con, 'read_errors', json.dumps(errors))
    con.execute("DELETE FROM meta WHERE key='incomplete'")
    con.commit()
    if _get(con, 'compact'):                             # wipe text stored by older masking rules from free pages too
        con.execute("INSERT INTO fts(fts) VALUES('optimize')")
        con.commit()
        con.execute('VACUUM')
        con.execute("DELETE FROM meta WHERE key='compact'")      # only now: an interrupted compaction is repeated
        con.commit()
    if not quiet:
        print('ok: %d files in window, %d re-indexed, %.1fs' % (len(found), done, time.time() - t0))
        if errors:
            print('could not read %d files or folders, see: hotmem.py coverage' % len(errors))
        for p in missing_roots():
            print('HOTMEM_ROOTS folder not found: %s' % p)
    return OK


def _drop(con, key):
    rids = [r for (r,) in con.execute('SELECT rid FROM rows WHERE path=?', (key,))]
    con.executemany('DELETE FROM fts WHERE rowid=?', [(r,) for r in rids])
    con.execute('DELETE FROM rows WHERE path=?', (key,))


# ---------- can the index be trusted right now? ----------

def _ago(seconds):
    return '%d min' % (seconds / 60) if seconds < 7200 else '%d h' % (seconds / 3600) if seconds < 172800 \
        else '%d days' % (seconds / 86400)


def health(con):
    """-> {'last': epoch or None, 'problems': [...], 'notes': [...]}.

    problems: reasons why an empty answer proves nothing (exit code 4). notes: smaller holes worth printing."""
    problems, notes = [], []
    last = _get(con, 'last_ingest')
    last = float(last) if last else None
    inc = _get(con, 'incomplete')
    if last is None:
        problems.append('no ingest has finished yet')
    elif time.time() - last > STALE_HOURS * 3600:
        problems.append('STALE: last finished ingest was %s ago' % _ago(time.time() - last))
    elif last - time.time() > 300:
        problems.append('last ingest is in the future: check the clock')
    if inc is not None:
        n = json.loads(inc)
        running = _lock_path().exists() and not _lock_is_dead(_lock_path())
        problems.append('INCOMPLETE: ingest %s%s' % ('is still running' if running else 'was interrupted',
                        ', %d of %d changed files read' % (n['done'], n['total']) if n else ''))
    elif last is not None and _get(con, 'index_version') != INDEX_VERSION:
        problems.append('index was built by another version of hotmem.py')
    if not problems and not con.execute('SELECT 1 FROM files LIMIT 1').fetchone():
        problems.append('the index is empty: no session files were found in the indexed folders')
    window = _get(con, 'window_days')
    if window and float(window) < DAYS:
        problems.append('index covers %g days, you asked for %g' % (float(window), DAYS))
    bad = json.loads(_get(con, 'read_errors') or '[]')
    if bad:
        notes.append('%d files or folders could not be read' % len(bad))
    notes += ['HOTMEM_ROOTS folder not found: %s' % p for p in missing_roots()]
    return {'last': last, 'problems': problems, 'notes': notes}


# ---------- search ----------

STOPWORDS = frozenset(
    'the and for with this that from have has had was were are not but you your what when where which who how '
    'can will would should could about into over than then there their them they its our out all any use using '
    'как что это для или при так его она они мне вот уже был все еще если когда чтобы'.split())


def _terms(q):
    """Words -> list of prefix terms, without repeats. Stopwords are skipped, unless the query has nothing else. Long words are cut to 5 letters: a crude stemmer that catches word forms
    in Russian and other inflected languages (памяти/память, sessions/session). Two-letter words written in upper case (CI, UI, DB, PR) are kept as exact
    tokens: they are usually acronyms, and a prefix term would also match longer words starting with them. The case check has to happen before
    lower-casing, so it runs on the original query. Stopwords fall back to being searched only when the query has neither content words nor acronyms:
    otherwise a stopword next to an acronym would match every session containing the stopword."""
    words = [w for w in re.findall(r'\w+', q.lower()) if len(w) >= 3]
    words = [w for w in words if w not in STOPWORDS]
    acronyms = ['"%s"' % w.lower() for w in re.findall(r'\w+', q) if len(w) == 2 and w.isupper() and w.isalpha()]
    if not words and not acronyms:
        words = [w for w in re.findall(r'\w+', q.lower()) if len(w) >= 3]
    terms = ['"%s"*' % (w[:5] if len(w) > 6 else w) for w in words]
    terms += acronyms
    return list(dict.fromkeys(terms))


def _fts_query(q):
    return ' OR '.join(_terms(q))


def search(q, n=8, everything=False):
    """-> (hits, last ingest). A row that holds all the words of the query beats a row that repeats one of them: the
    text score is multiplied by the squared share of matched words. Automated runs are weighted down and repeats of
    the same run are folded into one hit, unless everything=True."""
    if not DB.exists():
        return [], None
    con = connect()
    try:
        last = con.execute("SELECT value FROM meta WHERE key='last_ingest'").fetchone()
        terms = _terms(q)
        fq = ' OR '.join(terms)
        if not fq:
            return [], last and float(last[0])
        # one read transaction for the candidate query and the snippet lookups below, so a concurrent ingest()
        # cannot delete a kept row in between
        con.execute('BEGIN')
        # no snippet() here: it is costly, so it runs below only for the one row kept per session. The rows are
        # streamed: only the 10 best per session are held (the ranking counts no more hits than that)
        matched = {}                                    # rowid -> how many different query words it holds
        if len(terms) > 1:
            for term in terms:
                for (rid,) in con.execute('SELECT rowid FROM fts WHERE fts MATCH ?', (term,)):
                    matched[rid] = matched.get(rid, 0) + 1
        now = time.time()
        top = {}                                        # session -> min-heap of its best (score, rid, ...) rows
        for rid, path, source, session, ts, title, auto, s in con.execute(
                '''SELECT r.rid, r.path, r.source, r.session, r.ts, r.title, COALESCE(f.auto, 0), bm25(fts)
                   FROM fts JOIN rows r ON r.rid = fts.rowid LEFT JOIN files f ON f.path = r.path
                   WHERE fts MATCH ?''', (fq,)):
            words = matched.get(rid, 1)
            score = -s / (1 + _age_days(ts, path, now) / 7.0)     # relevance, gently decayed by age
            score *= (words / len(terms)) ** 2
            if auto and not everything:
                score *= AUTO_WEIGHT
            heap = top.setdefault(session, [])
            item = (score, -rid, path, source, ts, title, auto, words)
            if len(heap) < 10:
                heapq.heappush(heap, item)
            elif item > heap[0]:
                heapq.heapreplace(heap, item)
        # the best 400 of those rows overall, so a session with many long, chunked messages cannot fill the
        # candidate limit and push other sessions out
        kept = heapq.nlargest(400, ((it, session) for session, heap in top.items() for it in heap))
        best = {}
        for (score, nrid, path, source, ts, title, auto, words), session in kept:
            b = best.get(session)
            if b is None:
                best[session] = {'score': score, 'hits': 1, 'path': path, 'source': source, 'ts': ts,
                                 'title': title, 'rid': -nrid, 'session': session, 'auto': bool(auto),
                                 'matched': words, 'terms': len(terms), 'similar': 0}
            else:
                b['hits'] += 1
                b['auto'] = b['auto'] and bool(auto)
        # rank and cap to n first, so snippet() (one FTS MATCH each) runs only for the sessions returned
        ranked = sorted(best.values(), key=lambda b: b['score'] * (1 + 0.1 * min(b['hits'], 10)), reverse=True)
        if not everything:
            ranked = _fold_repeats(ranked)
        out = []
        for b in ranked:
            if len(out) >= n:
                break
            row = con.execute("SELECT snippet(fts, 0, '«', '»', '…', 14), text FROM fts WHERE fts MATCH ? AND rowid = ?",
                              (fq, b.pop('rid'))).fetchone()
            if row is None:                              # not expected inside one transaction; skip, do not crash
                continue
            clean = mask_secrets(row[1])                 # rows of an index built by 1.0 may still hold a key
            b['snippet'] = row[0] if clean == row[1] else clean[:200]
            b['title'] = mask_secrets(b['title'])
            out.append(b)
    finally:
        con.close()
    return out, last and float(last[0])


def _fold_repeats(ranked):
    """Keep the best run of each repeated automated job. Runs are the same job when their titles match once digits
    (dates, counters) are ignored. Human sessions are never folded."""
    out, first = [], {}
    for b in ranked:
        key = re.sub(r'[\d\W_]+', ' ', b['title'].lower()).strip() if b['auto'] else ''
        if key and key in first:
            first[key]['similar'] += 1
            continue
        if key:
            first[key] = b
        out.append(b)
    return out


@functools.lru_cache(maxsize=8192)
def _ts_epoch(ts):
    """Epoch seconds of a stored timestamp, or None when it cannot be parsed. Chunks of one message share a ts.
    Agents write UTC with a trailing Z; a timestamp without a zone is read as local time."""
    try:
        parsed = time.strptime(ts[:19], '%Y-%m-%dT%H:%M:%S')
        return calendar.timegm(parsed) if ts.endswith('Z') else time.mktime(parsed)
    except (ValueError, TypeError):
        return None


def _age_days(ts, path, now):
    epoch = _ts_epoch(ts)
    if epoch is not None:
        return max(0.0, (now - epoch) / 86400)
    try:
        return (now - os.path.getmtime(path)) / 86400
    except OSError:
        return DAYS


def _fmt(hits, last, state=None):
    age = _ago(max(0, time.time() - last)) + ' ago' if last else 'never'
    lines = ['hot search (last %d days, index built %s):' % (DAYS, age)]
    lines += _warnings(state)
    for h in hits:
        tags = [h['source']] + (['auto'] if h['auto'] else []) + [(h['ts'] or '')[:16]]
        if h['terms'] > 1:
            tags.append('%d/%d words' % (h['matched'], h['terms']))
        title = h['title'][:80] + (' (+%d similar runs)' % h['similar'] if h['similar'] else '')
        lines.append('- [%s] %s | %s | %s' % (' · '.join(tags), title, h['snippet'].replace('\n', ' '), h['path']))
    return '\n'.join(lines)


def _warnings(state):
    return ['! ' + w for w in state['problems'] + state['notes']] if state else []


def _state():
    con = connect()
    try:
        return health(con)
    finally:
        con.close()


def search_cli(args):
    everything = '--all' in args
    q = ' '.join(a for a in args if a != '--all')
    if not DB.exists():
        print('no index at %s, so this is not an answer. Run: python3 hotmem.py ingest' % DB)
        return NO_INDEX
    if not _terms(q):
        print('nothing found: the query has no searchable words (3+ letters, or an upper-case pair like CI)')
        return USAGE
    hits, last = search(q, everything=everything)
    state = _state()
    if hits:
        print(_fmt(hits, last, state))
        return OK
    if state['problems'] or state['notes']:                # an unread folder or file may hold the answer
        print('nothing found, but the index cannot prove absence:')
        print('\n'.join(_warnings(state)))
        print('Run: python3 hotmem.py ingest, then search again')
        return NOT_CURRENT
    print('nothing found in the last %d days (index built %s ago)' % (DAYS, _ago(max(0, time.time() - last))))
    print('\n'.join(_warnings(state) + ['This covers indexed folders only: python3 hotmem.py coverage']))
    return NOTHING


# ---------- coverage: is silence real? ----------

def coverage_rows(con, last):
    """One row per agent folder: session files on disk in the window vs files the index has read.

    It walks the disk again and does not trust what ingest reported about itself.
      pending  changed after the last finished ingest: the next ingest picks it up
      missing  older than that ingest and still not in the index: a real hole
      unread   compressed sessions that hotmem.py cannot open"""
    cutoff = time.time() - DAYS * 86400
    known = {p: (m, s) for p, m, s in con.execute('SELECT path, mtime, size FROM files')}
    with_text = {p for (p,) in con.execute('SELECT DISTINCT path FROM rows')}
    out, seen = [], set()
    scan = roots()
    present = {n for n, _ in scan}
    for source, root in scan:
        errors = []
        r = {'agent': source, 'folder': str(root), 'on_disk': 0, 'indexed': 0, 'pending': 0, 'missing': 0, 'unread': 0}
        texts = 0
        for path, mtime, size in _walk(root, cutoff, errors):
            if path in seen:
                continue
            seen.add(path)
            if path.lower().endswith(('.jsonl.zst', '.jsonl.gz')):
                r['on_disk'] += 1
                r['unread'] += 1
            elif _wanted(source, path):
                r['on_disk'] += 1
                if known.get(path) == (mtime, size):
                    r['indexed'] += 1
                    texts += path in with_text
                else:
                    r['pending' if mtime > last else 'missing'] += 1
        r['unread'] += len(errors)
        r['status'] = 'GAP' if r['missing'] or r['unread'] else 'ok'
        if r['indexed'] and not texts:
            r['status'] = 'NO TEXT'                       # files were read, but the format was not understood
        out.append(r)
    for name, root in DEFAULT_ROOTS:
        if name not in present:
            out.append({'agent': name, 'folder': str(root), 'on_disk': 0, 'indexed': 0, 'pending': 0, 'missing': 0,
                        'unread': 0, 'status': 'no folder'})
    for root in missing_roots():
        out.append({'agent': 'extra', 'folder': str(root), 'on_disk': 0, 'indexed': 0, 'pending': 0, 'missing': 0,
                    'unread': 0, 'status': 'OFFLINE'})
    for name, rel, pattern, kind in OTHER_AGENTS:
        root = HOME / rel
        if not root.is_dir():
            continue
        n = sum(1 for path, _, _ in _walk(root, cutoff, []) if path not in seen
                and re.fullmatch(pattern, os.path.basename(path)))
        if n:
            out.append({'agent': name, 'folder': str(root), 'on_disk': n, 'indexed': 0, 'pending': 0, 'missing': n,
                        'unread': 0, 'status': 'NOT INDEXED (%s)' % kind})
    return out


def coverage(args):
    as_json, ignore, rest = '--json' in args, set(), [a for a in args if a != '--json']
    if len(rest) == 2 and rest[0] == '--ignore':
        ignore = set(rest[1].split(','))
    elif rest:
        print('usage: hotmem.py coverage [--json] [--ignore NAME[,NAME]]')
        return USAGE
    if not DB.exists():
        print('no index at %s, cannot judge coverage. Run: python3 hotmem.py ingest' % DB)
        return NO_INDEX
    con = connect()
    try:
        state = health(con)
        rows = [r for r in coverage_rows(con, state['last'] or 0) if r['agent'] not in ignore]
    finally:
        con.close()
    gaps = [r for r in rows if r['status'] not in ('ok', 'no folder')]
    if state['problems'] or not any(r['on_disk'] for r in rows):
        verdict, code = 'CANNOT JUDGE', NOT_CURRENT       # an old index, or no sessions at all, proves nothing
    elif gaps:
        verdict, code = 'GAPS', NOTHING
    else:
        verdict, code = 'COVERED', OK
    if as_json:
        print(json.dumps({'verdict': verdict, 'days': DAYS, 'last_ingest': state['last'], 'problems': state['problems'],
                          'notes': state['notes'], 'rows': rows}, ensure_ascii=False, indent=1))
        return code
    print('coverage (last %g days, index built %s)' % (DAYS, _ago(max(0, time.time() - state['last'])) + ' ago'
                                                      if state['last'] else 'never'))
    print('\n'.join(_warnings(state) + ['%-13s %8s %8s %8s %8s %7s  %-20s %s' % (
        'agent', 'on disk', 'indexed', 'pending', 'missing', 'unread', 'status', 'folder')]))
    for r in rows:
        print('%-13s %8d %8d %8d %8d %7d  %-20s %s' % (r['agent'], r['on_disk'], r['indexed'], r['pending'],
                                                      r['missing'], r['unread'], r['status'], r['folder']))
    print('verdict: %s' % verdict)
    return code


# ---------- Claude Code hook ----------

def hook():
    """UserPromptSubmit hook. Searches once per session (first real prompt). Never breaks the prompt.
    When the index cannot be trusted and nothing was found, it says so once and tries again on the next prompt."""
    try:
        data = json.loads(sys.stdin.buffer.read().decode('utf-8', errors='replace'))
        prompt, sid = (data.get('prompt') or '').strip(), data.get('session_id') or 'x'
        mark = DB.parent / 'seen' / re.sub(r'[^\w-]', '_', sid)
        warned = mark.exists() and mark.read_text(encoding='utf-8') == 'unavailable'
        if len(prompt) < 12 or prompt.startswith('/') or (mark.exists() and not warned):
            return 0
        hits, problems = [], ['no index yet, run: hotmem.py ingest']
        try:
            if DB.exists():
                found, last = search(prompt[:300], n=4)
                hits = [h for h in found if h['session'] != sid][:3]      # a resumed session must not find itself
                state = _state()
                problems = state['problems']
        except sqlite3.Error as e:
            hits, problems = [], ['index not readable (%s)' % type(e).__name__]
        _ensure_db_dir()                                     # keeps ~/.hotmem private when the hook runs first
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text('unavailable' if problems and not hits else str(time.time()), encoding='utf-8')
        if hits:
            ctx = _fmt(hits, last, state) + '\nMaybe this was already done: check before starting.'
        elif problems and not warned:
            ctx = ('hot search is not available: %s. This does NOT mean the topic is new: check past sessions another way.'
                   % '; '.join(problems))
        else:
            return 0
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': ctx}}))
    except Exception:
        pass
    return 0


def stats():
    if not DB.exists():
        print('no index yet: run  python3 hotmem.py ingest')
        return NO_INDEX
    con = connect()
    try:
        for source, files, auto, rows in con.execute(
                '''SELECT f.source, COUNT(*), SUM(f.auto), SUM((SELECT COUNT(*) FROM rows r WHERE r.path=f.path))
                   FROM files f GROUP BY f.source'''):
            print('%-7s files=%-6d automated=%-6d messages=%d' % (source, files, auto or 0, rows or 0))
        state = health(con)
    finally:
        con.close()
    last = state['last']
    print('last ingest: %s' % ('%s (%s ago)' % (time.strftime('%Y-%m-%d %H:%M', time.localtime(last)),
                                               _ago(max(0, time.time() - last))) if last else 'never'))
    print('\n'.join(_warnings(state) + ['roots: ' + ', '.join(str(p) for _, p in roots())]))
    return NOT_CURRENT if state['problems'] else OK


def _utf8_stdio():
    """Pipes use the locale code page on Windows; agents and hooks exchange UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def main(argv):
    _utf8_stdio()
    cmd, args = (argv[1] if len(argv) > 1 else 'help'), argv[2:]
    try:
        if cmd == 'ingest':
            if not args:
                return ingest()
            if len(args) == 2 and args[0] == '--budget' and re.fullmatch(r'\d+(\.\d+)?', args[1]):
                return ingest(budget=float(args[1]))
            print('usage: hotmem.py ingest [--budget SECONDS]')
            return USAGE
        if cmd == 'search' and args:
            return search_cli(args)
        if cmd == 'coverage':
            return coverage(args)
        if cmd == 'stats':
            return stats()
    except sqlite3.Error as e:
        print('index not readable: %s (%s). If it is not just busy, delete the file and run ingest' % (DB, e))
        return NO_INDEX
    except OSError as e:                                 # e.g. no permission: must not exit with 1, "nothing found"
        print('cannot use the index %s: %s' % (DB, e))
        return NO_INDEX
    if cmd == 'hook':
        return hook()
    print(__doc__)
    return OK if cmd in ('help', '-h', '--help') else USAGE


if __name__ == '__main__':
    sys.exit(main(sys.argv))
