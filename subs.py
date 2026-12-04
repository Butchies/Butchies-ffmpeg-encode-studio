"""Untertitel-KI (ab 1.12.0): Songtext + Zeiten für YouTube (.srt je Sprache).

Ablauf in mehreren Durchläufen (alles offline, ohne PyTorch):
  0  Gesang betonen (FFmpeg-Filter, optional)
  1  Hören: faster-whisper mit Wortzeiten (großes Modell „large-v3-turbo“ oder – sofort verfügbar – „base“)
  2  Ausrichten: Der vom Nutzer eingefügte Text wird Wort für Wort auf die erkannten Wörter gelegt
     (Sequenz-Abgleich, Wiederholungen / Einschübe / abgewandelte Wörter werden erkannt)
  3  Nachschärfen: unsichere Zeilen werden einzeln noch einmal gehört (Text der Zeile als Hinweis)
  4  Prüfen: zu kurz, zu lang, Überschneidungen, zu viele Zeichen
  5  Schreiben: .srt je Sprache

Die Zuordnung weiterer Sprachen (z. B. Deutsch) geschieht Zeile für Zeile über die Reihenfolge des Haupttexts.
"""
import difflib
import json
import os
import re
import threading
import urllib.request
from pathlib import Path

import lyrics as _lyrics

# ---------- Modelle ----------
MODELS = {
    'turbo': {'name': 'Whisper large-v3-turbo', 'repo': 'deepdml/faster-whisper-large-v3-turbo-ct2', 'dir': 'whisper-large-v3-turbo',
              'files': ['config.json', 'preprocessor_config.json', 'tokenizer.json', 'vocabulary.json', 'model.bin'], 'mb': 1620},
}
FILLER = {'oh', 'ooh', 'oooh', 'ah', 'aah', 'ahh', 'yeah', 'yea', 'hey', 'ay', 'uh', 'uh-huh', 'la', 'na', 'woah', 'whoa', 'woo', 'mm', 'mmm', 'hmm',
          'ha', 'ho', 'huh', 'eh', 'oi', 'ey', 'o', 'ohh', 'yeh'}
MAX_CHARS = 42            # Zeichen je Untertitel-Zeile (YouTube-Empfehlung)
MIN_DUR = 1.0
MAX_DUR = 7.0
GAP = 0.04


def norm(tok):
    t = (tok or '').lower().replace('’', "'").replace('`', "'")
    return re.sub(r"[^\wäöüß']+", '', t, flags=re.U).strip("'_")


def tokens(text):
    return [n for n in (norm(x) for x in re.split(r'\s+', text or '')) if n]


def split_lines(text):
    return [l.strip() for l in (text or '').replace('\r', '').split('\n') if l.strip()]


# ---------- Modell-Verwaltung (Download auf Wunsch) ----------
class SubModel:
    """Großes Erkennungsmodell: liegt nach dem Herunterladen offline im Einstellungsordner."""

    def __init__(self, folder, key='turbo'):
        self.key = key
        self.spec = MODELS[key]
        self.folder = Path(folder) / self.spec['dir']
        self.dl = {'state': 'idle', 'percent': 0, 'error': ''}
        self.model = None
        self.lock = threading.Lock()

    def ok(self):
        return all((self.folder / f).is_file() and (self.folder / f).stat().st_size > 0 for f in self.spec['files'])

    def status(self):
        return {'name': self.spec['name'], 'ok': self.ok(), 'mb': self.spec['mb'], 'download': dict(self.dl)}

    def download(self):
        if self.dl['state'] == 'running':
            return
        self.dl = {'state': 'running', 'percent': 0, 'error': '', 'phase': 'Verbinde mit dem Server …', 'mb': 0, 'total_mb': self.spec['mb'], 'speed': 0.0}
        threading.Thread(target=self._download, daemon=True).start()

    def _download(self):
        """Lädt die Dateien mit Wiederaufnahme (Range) und bis zu 6 Versuchen; zeigt MB und Tempo."""
        import time
        base = 'https://huggingface.co/%s/resolve/main/' % self.spec['repo']
        sizes = {'model.bin': self.spec['mb'] * 1_000_000}
        total = sum(sizes.get(f, 1_000_000) for f in self.spec['files'])
        done, t0, last = 0, time.time(), [time.time(), 0]
        self.dl.update(phase='Verbinde mit dem Server …', mb=0, total_mb=self.spec['mb'], speed=0.0)
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            for name in self.spec['files']:
                dest = self.folder / name
                if dest.is_file() and dest.stat().st_size > 0:
                    done += sizes.get(name, 1_000_000)
                    continue
                part = dest.with_suffix(dest.suffix + '.part')
                err = None
                for attempt in range(6):
                    try:
                        have = part.stat().st_size if part.is_file() else 0
                        hdr = {'User-Agent': 'ffmpeg_encode-Studio'}
                        if have:
                            hdr['Range'] = 'bytes=%d-' % have
                        with urllib.request.urlopen(urllib.request.Request(base + name, headers=hdr), timeout=30) as r:
                            if have and r.status != 206:      # Server kann nicht fortsetzen -> von vorn
                                have = 0
                            clen = int(r.headers.get('Content-Length') or 0)
                            real = (clen + have) if clen else sizes.get(name, 1_000_000)
                            sizes[name] = real
                            total = sum(sizes.get(f, 1_000_000) for f in self.spec['files'])
                            got = have
                            with open(part, 'ab' if have else 'wb') as f:
                                while True:
                                    chunk = r.read(1 << 18)
                                    if not chunk:
                                        break
                                    f.write(chunk)
                                    got += len(chunk)
                                    now = time.time()
                                    if now - last[0] >= 0.5:
                                        sp = (got - last[1]) / max(now - last[0], 1e-3) / 1e6 if last[1] <= got else 0.0
                                        last[0], last[1] = now, got
                                        self.dl.update(percent=round((done + got) / max(total, 1) * 100, 1), phase='',
                                                       mb=int((done + got) / 1e6), total_mb=int(total / 1e6), speed=round(sp, 1))
                        if clen and part.stat().st_size < real:
                            raise IOError('Verbindung unterbrochen')
                        err = None
                        break
                    except Exception as ex:  # noqa: BLE001
                        err = ex
                        self.dl['phase'] = 'Verbindung unterbrochen – neuer Versuch %d von 6 …' % (attempt + 2)
                        time.sleep(2 + attempt * 2)
                if err is not None:
                    raise err
                os.replace(part, dest)
                done += sizes.get(name, 1_000_000)
            self.dl = {'state': 'done', 'percent': 100, 'error': ''}
        except Exception as ex:  # noqa: BLE001
            self.dl = {'state': 'error', 'percent': 0, 'error': 'Download fehlgeschlagen – bitte Internetverbindung prüfen (%s). Beim nächsten Klick geht es dort weiter, wo es aufgehört hat.' % ex}

    def load(self):
        if self.model is None:
            WhisperModel = _lyrics.Lyrics._import()
            threads = max(1, min(8, (os.cpu_count() or 2)))
            self.model = WhisperModel(str(self.folder), device='cpu', compute_type='int8', cpu_threads=threads)
        return self.model


# ---------- Hören (Durchlauf 1 und 3) ----------
def hear(model, samples_16k, progress=None, prompt='', hotwords=None, language=None, beam=5):
    """Whisper mit Wortzeiten. Rückgabe: (Wörter [{w,s,e,p}], Sprache)."""
    total = max(1.0, len(samples_16k) / 16000)
    kw = dict(beam_size=beam, best_of=1, vad_filter=False, word_timestamps=True, condition_on_previous_text=False,
              temperature=0.0, no_speech_threshold=0.6, language=language or None)
    hw = ' '.join(hotwords or [])[:300]
    try:
        segs, info = model.transcribe(samples_16k, initial_prompt=(prompt or None), hotwords=hw or None, **kw)
    except TypeError:                                   # ältere faster-whisper-Version ohne hotwords
        segs, info = model.transcribe(samples_16k, initial_prompt=((prompt + ' ' + hw).strip() or None), **kw)
    out = []
    for s in segs:
        if getattr(s, 'no_speech_prob', 0) >= 0.85:
            continue
        for w in (s.words or []):
            t = (w.word or '').strip()
            if t:
                out.append({'w': t, 's': round(float(w.start), 3), 'e': round(float(w.end), 3), 'p': round(float(getattr(w, 'probability', 1.0)), 2)})
        if progress:
            progress(min(1.0, float(s.end) / total))
    return out, getattr(info, 'language', '') or ''


# ---------- Ausrichten (Durchlauf 2) ----------
_SIM = {}


def sim(a, b):
    """Ähnlichkeit zweier Wörter 0..1 (1 = gleich)."""
    if a == b:
        return 1.0
    k = (a, b)
    v = _SIM.get(k)
    if v is None:
        if not a or not b or abs(len(a) - len(b)) > max(3, len(a) // 2) or a[0] != b[0] and a[-1] != b[-1] and len(a) < 4:
            v = 0.0
        else:
            v = difflib.SequenceMatcher(None, a, b).ratio()
        if len(_SIM) > 200000:
            _SIM.clear()
        _SIM[k] = v
    return v


def align_tokens(U, R):
    """Sequenzabgleich (Needleman-Wunsch, Lücken am Anfang/Ende frei).
    U: Wörter des Nutzertexts, R: erkannte Wörter (normiert). Rückgabe: je U-Wort Index in R oder None und die Ähnlichkeit."""
    n, m = len(U), len(R)
    GU, GR = -0.45, -0.25                              # Wort fehlt im Gesang / Wort zusätzlich im Gesang
    MIS = -0.55
    sc = [[0.0] * (m + 1) for _ in range(n + 1)]
    bk = [[0] * (m + 1) for _ in range(n + 1)]         # 1 diagonal, 2 hoch (U übersprungen), 3 links (R übersprungen)
    for i in range(1, n + 1):
        sc[i][0] = sc[i - 1][0] + GU
        bk[i][0] = 2
    for i in range(1, n + 1):
        ui = U[i - 1]
        row, prev, brow = sc[i], sc[i - 1], bk[i]
        for j in range(1, m + 1):
            s = sim(ui, R[j - 1])
            d = prev[j - 1] + (2.0 * s if s >= 0.7 else -9.0)   # nur ähnliche Wörter paaren, Ersatzwörter laufen als Lücke
            u = prev[j] + GU
            l = row[j - 1] + (GR if i < n else 0.0)      # nach dem letzten Wort ist Zusatz frei
            if d >= u and d >= l:
                row[j], brow[j] = d, 1
            elif u >= l:
                row[j], brow[j] = u, 2
            else:
                row[j], brow[j] = l, 3
    # Rückweg vom besten Ende in letzter Zeile
    j = max(range(m + 1), key=lambda x: sc[n][x]) if m else 0
    i = n
    match = [None] * n
    while i > 0:
        b = bk[i][j] if j > 0 else 2
        if b == 1:
            match[i - 1] = j - 1
            i -= 1
            j -= 1
        elif b == 2:
            i -= 1
        else:
            j -= 1
    return match


def build_from_text(words, primary_lines, depth=0):
    """Haupttext auf erkannte Wörter legen. Rückgabe: Zeilenliste (Zeitreihenfolge)."""
    R = [norm(w['w']) for w in words]
    flat, owner = [], []
    for li, line in enumerate(primary_lines):
        for t in tokens(line):
            flat.append(t)
            owner.append(li)
    match = align_tokens(flat, R) if flat and R else [None] * len(flat)
    used = set(j for j in match if j is not None)
    per = [[] for _ in primary_lines]                  # je Zeile: (U-Wort, R-Index)
    for k, j in enumerate(match):
        per[owner[k]].append((flat[k], j))
    for li in range(len(primary_lines)):                # Zufallstreffer (ein einzelnes Wort) verwerfen
        n_all = len(per[li])
        got = [x for x in per[li] if x[1] is not None]
        if n_all >= 3 and len(got) < 0.34 * n_all:
            for t, j in got:
                used.discard(j)
            per[li] = [(t, None) for t, _ in per[li]]
    out = []
    for li, line in enumerate(primary_lines):
        hits = [(t, j) for t, j in per[li] if j is not None]
        n_tok = max(1, len(per[li]))
        if not hits:
            out.append({'src': li, 'text': line, 'start': None, 'end': None, 'flag': 'fehlt', 'sung': '', 'kind': 'text', 'conf': 0.0})
            continue
        idx = [j for _, j in hits]
        a, b = min(idx), max(idx)
        same = sum(1 for t, j in hits if sim(t, R[j]) >= 0.85)
        cov = len(hits) / n_tok
        conf = same / n_tok
        flag = ''
        if conf < 0.85 or cov < 0.7:
            flag = 'anders'
            for _ in range(2):                        # ersetztes letztes Wort gehört noch zur Zeile
                if b + 1 < len(words) and (b + 1) not in used and words[b + 1]['s'] - words[b]['e'] < 0.5 and norm(words[b + 1]['w']) not in FILLER:
                    b += 1
        used.update(range(a, b + 1))                   # Ersatzwörter innerhalb der Zeile gehören dazu
        sung_words = [words[j]['w'] for j in range(a, b + 1)]
        out.append({'src': li, 'text': line, 'start': words[a]['s'], 'end': words[b]['e'], 'flag': flag,
                    'sung': ' '.join(sung_words) if flag else '', 'kind': 'text', 'conf': round(conf, 2), 'ra': a, 'rb': b})
    # Nicht zugeordnete erkannte Wörter -> Wiederholung oder Einschub
    extra = []
    j = 0
    while j < len(words):
        if j in used:
            j += 1
            continue
        k = j
        while k < len(words) and k not in used:
            k += 1
        run = list(range(j, k))
        # Wörter, die mitten in einer Textzeile liegen (Ersatzwort), gehören zu dieser Zeile
        inside = any(L.get('ra') is not None and L['ra'] < j and k - 1 < L['rb'] for L in out)
        if not inside and run:
            extra.append(run)
        j = k
    for run in extra:
        txt = ' '.join(words[x]['w'] for x in run)
        rt = tokens(txt)
        s, e = words[run[0]]['s'], words[run[-1]]['e']
        if depth == 0 and len(rt) >= 3:                 # Wiederholung (z. B. Refrain öfter gesungen als im Text)?
            sub = build_from_text([words[x] for x in run], primary_lines, depth=1)
            reps = [L for L in sub if L.get('start') is not None and L.get('conf', 0) >= 0.6]
            covered = sum(L['rb'] - L['ra'] + 1 for L in reps)
            if reps and covered >= 0.6 * len(run):
                for L in reps:
                    out.append({'src': L['src'], 'text': L['text'], 'start': L['start'], 'end': L['end'], 'flag': L['flag'], 'sung': L['sung'], 'kind': 'repeat', 'conf': L['conf']})
                continue
        if rt and all(w in FILLER for w in rt):
            out.append({'src': None, 'text': txt, 'start': s, 'end': e, 'flag': 'einschub', 'sung': '', 'kind': 'extra', 'conf': 0.0, 'skip': True})
        elif rt:
            out.append({'src': None, 'text': txt, 'start': s, 'end': e, 'flag': 'zusatz', 'sung': '', 'kind': 'extra', 'conf': 0.0})
    timed = [L for L in out if L['start'] is not None]
    untimed = [L for L in out if L['start'] is None]
    timed.sort(key=lambda L: (L['start'], L['end']))
    return timed + untimed


def lines_from_words(words, target=None):
    """Ohne Haupttext: erkannte Wörter nach Pausen und Länge zu Zeilen gruppieren.
    target: Zeilenzahl der vorhandenen Übersetzung – dann wird an den größten Pausen geteilt, damit beides zusammenpasst."""
    out, cur = [], []
    if target and 1 < target < len(words):
        gaps = sorted(range(1, len(words)), key=lambda k: -(words[k]['s'] - words[k - 1]['e']))[:target - 1]
        cuts = set(gaps)
        for k, w in enumerate(words):
            if k in cuts and cur:
                out.append({'src': len(out), 'text': ' '.join(x['w'] for x in cur).strip(), 'start': cur[0]['s'], 'end': cur[-1]['e'], 'flag': '', 'sung': '', 'kind': 'heard', 'conf': 1.0})
                cur = []
            cur.append(w)
        if cur:
            out.append({'src': len(out), 'text': ' '.join(x['w'] for x in cur).strip(), 'start': cur[0]['s'], 'end': cur[-1]['e'], 'flag': '', 'sung': '', 'kind': 'heard', 'conf': 1.0})
        return out

    def close():
        if cur:
            txt = ' '.join(w['w'] for w in cur).strip()
            out.append({'src': len(out), 'text': txt, 'start': cur[0]['s'], 'end': cur[-1]['e'], 'flag': '', 'sung': '', 'kind': 'heard', 'conf': 1.0})
    for w in words:
        if cur and (w['s'] - cur[-1]['e'] > 0.7 or len(' '.join(x['w'] for x in cur + [w])) > MAX_CHARS or w['e'] - cur[0]['s'] > 6.0):
            close()
            cur = []
        cur.append(w)
    close()
    return out


# ---------- weitere Sprachen ----------
def map_translation(lines, tr_lines, n_primary):
    """Übersetzung je Zeile. Wiederholungen übernehmen die Übersetzung ihrer Quellzeile.
    Rückgabe: (Liste je Zeile, Hinweis)."""
    res, note = [], ''
    if not tr_lines:
        return [''] * len(lines), ''
    if len(tr_lines) == n_primary:
        src_map = lambda L: L.get('src')
    else:
        note = 'Die Zeilenzahl passt nicht (%d Original, %d Übersetzung) – Zuordnung nach Position, bitte prüfen.' % (n_primary, len(tr_lines))
        src_map = lambda L: None if L.get('src') is None else min(len(tr_lines) - 1, int(round(L['src'] * (len(tr_lines) - 1) / max(1, n_primary - 1))))
    for L in lines:
        i = src_map(L)
        res.append(tr_lines[i] if i is not None and 0 <= i < len(tr_lines) else '')
    return res, note


# ---------- Prüfen (Durchlauf 4) ----------
def check(lines):
    """Zeiten glätten: Überschneidung, Mindest-/Höchstdauer. Fügt Hinweise hinzu."""
    use = [L for L in lines if L.get('start') is not None and not L.get('skip')]
    use.sort(key=lambda L: L['start'])
    for k, L in enumerate(use):
        nxt = use[k + 1]['start'] if k + 1 < len(use) else None
        L['end'] = round(max(L['end'], L['start'] + 0.3) + 0.12, 2)
        if nxt is not None and L['end'] > nxt - GAP:
            L['end'] = round(max(L['start'] + 0.3, nxt - GAP), 2)
        if L['end'] - L['start'] < MIN_DUR and (nxt is None or nxt - L['start'] > MIN_DUR + GAP):
            L['end'] = round(L['start'] + MIN_DUR, 2)
        warn = []
        if L['end'] - L['start'] > MAX_DUR:
            warn.append('lang')
        if L.get('flag') == '' and warn:
            L['flag'] = 'lang'
        L['warn'] = warn
    return lines


# ---------- SRT ----------
def srt_time(t):
    t = max(0.0, float(t))
    ms = int(round(t * 1000))
    return '%02d:%02d:%02d,%03d' % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)


def wrap(text):
    """Lange Zeilen in höchstens zwei Zeilen teilen (am Leerzeichen nahe der Mitte)."""
    text = (text or '').strip()
    if len(text) <= MAX_CHARS or ' ' not in text:
        return text
    mid = len(text) // 2
    cand = [i for i, c in enumerate(text) if c == ' ']
    cut = min(cand, key=lambda i: abs(i - mid))
    return text[:cut] + '\n' + text[cut + 1:]


def to_srt(items):
    """items: [{start,end,text}] -> SRT-Text (UTF-8)."""
    rows = [x for x in items if x.get('text', '').strip() and x.get('start') is not None]
    rows.sort(key=lambda x: x['start'])
    out = []
    for n, x in enumerate(rows, 1):
        out.append('%d\n%s --> %s\n%s\n' % (n, srt_time(x['start']), srt_time(max(x['end'], x['start'] + 0.2)), wrap(x['text'])))
    return '\n'.join(out)


def write_files(folder, stem, langs, lines, texts_by_lang):
    """Je Sprache eine .srt. lines: Endzeilen (mit 'include'), texts_by_lang: {code: [Text je Zeile]}."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    safe = re.sub(r'[^\w .\-()äöüÄÖÜß]+', '', stem).strip() or 'Song'
    for code in langs:
        txts = texts_by_lang.get(code) or []
        items = []
        for i, L in enumerate(lines):
            if not L.get('include', True) or L.get('start') is None:
                continue
            items.append({'start': L['start'], 'end': L['end'], 'text': txts[i] if i < len(txts) else ''})
        p = folder / ('%s.%s.srt' % (safe, code))
        p.write_text(to_srt(items), encoding='utf-8-sig')
        paths.append(str(p))
    return paths


# ---------- Gesamtablauf ----------
def lang_of(code):
    return (code or '').lower()[:2]


def refine(model, samples, lines, progress=None, hotwords=None):
    """Durchlauf 3: unsichere Zeilen einzeln erneut hören (Fenster um die Zeile, Zeilentext als Hinweis)."""
    flagged = [L for L in lines if L.get('flag') in ('anders', 'fehlt') and L.get('start') is not None and L.get('kind') == 'text'][:12]
    for k, L in enumerate(flagged):
        a = max(0.0, L['start'] - 1.0)
        b = min(len(samples) / 16000, L['end'] + 1.0)
        chunk = samples[int(a * 16000):int(b * 16000)]
        if len(chunk) < 16000:
            continue
        try:
            ws, _ = hear(model, chunk, None, prompt=L['text'], hotwords=hotwords, beam=5)
        except Exception:  # noqa: BLE001
            continue
        if not ws:
            continue
        for w in ws:
            w['s'] += a
            w['e'] += a
        res = build_from_text(ws, [L['text']])
        if res and res[0].get('start') is not None and res[0].get('conf', 0) > L.get('conf', 0):
            r0 = res[0]
            L.update(start=round(r0['start'], 3), end=round(r0['end'], 3), conf=r0['conf'], flag=r0['flag'], sung=r0['sung'])
        if progress:
            progress((k + 1) / len(flagged))
    return lines


def run(model, samples, texts, audio_lang_hint='', progress=None, hotwords=None, refine_model=None):
    """Alles in einem Aufruf (Durchläufe 1–4). texts: {Sprachcode: Text}. progress(step, 0..1).
    Rückgabe: dict mit lines (Zeitliste) und texts ({Code: [Text je Zeile]}), primary, note."""
    texts = {lang_of(k): v for k, v in (texts or {}).items() if (v or '').strip()}
    guess = next(iter(texts), '')
    # Durchlauf 1: hören
    prompt = ''
    if audio_lang_hint and audio_lang_hint in texts:
        prompt = ' '.join(split_lines(texts[audio_lang_hint]))[:220]
    words, lang = hear(model, samples, (lambda f: progress(1, f)) if progress else None, prompt=prompt, hotwords=hotwords,
                       language=(audio_lang_hint or None))
    lang = lang_of(lang) or audio_lang_hint
    if not words:
        raise RuntimeError('Es wurde kein Gesang erkannt. Versuche „Gesang betonen“ oder ein genaueres Modell.')
    # Haupttext bestimmen
    primary = lang if lang in texts else ''
    heard_mode = not primary
    note = ''
    if progress:
        progress(2, 0.0)
    if primary:
        plines = split_lines(texts[primary])
        lines = build_from_text(words, plines)
        n_primary = len(plines)
    else:
        lines = lines_from_words(words, len(split_lines(next(iter(texts.values()), ''))) if texts else None)
        primary = lang or 'xx'
        n_primary = len(lines)
        if texts:
            note = 'Kein Text in der gesungenen Sprache (%s) – die Zeilen kommen vom Hören, die Übersetzung wird nach Reihenfolge zugeordnet.' % (lang.upper() or '?')
    if progress:
        progress(2, 1.0)
    # Durchlauf 3
    if refine_model is not None:
        refine(refine_model, samples, lines, (lambda f: progress(3, f)) if progress else None, hotwords)
    if progress:
        progress(3, 1.0)
    # Durchlauf 4
    check(lines)
    out_texts = {}
    for code, txt in texts.items():
        if code == primary and not heard_mode:
            out_texts[code] = [L['text'] for L in lines]
            continue
        tl = split_lines(txt)
        res, n = map_translation(lines, tl, n_primary)
        out_texts[code] = res
        note = (note + ' ' + n).strip() if n else note
    if primary not in out_texts:
        out_texts[primary] = [L['text'] for L in lines]
    for L in lines:
        L.setdefault('include', not L.get('skip', False) and L.get('start') is not None)
    return {'primary': primary, 'lang': lang, 'lines': lines, 'texts': out_texts, 'note': note}


# ---------- Gesang betonen (FFmpeg-Filter) ----------
VOCAL_FILTER = 'pan=mono|c0=0.5*c0+0.5*c1,highpass=f=140,lowpass=f=6000,acompressor=threshold=0.05:ratio=3:attack=5:release=120,dynaudnorm=f=250:g=7'
