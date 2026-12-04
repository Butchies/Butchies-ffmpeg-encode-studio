"""Bild-Effekte für ffmpeg_encode Studio (ab 1.3.0).

Partikel-Effekte (Funken, Schnee, Regen, Lichtkreise …) werden EINMAL als nahtlos kachelbare Graustufen-Felder
(numpy) gezeichnet und im Video nur noch mit dem FFmpeg-Filter `scroll` verschoben – das ist schnell, auch in 4K.
  Felder (3 Tiefen) -> scroll -> aufhellen -> (Flackern/Funkeln multiplizieren) -> Deckkraft -> Maske
  Farbe (aus dem Bild / eigene / Regenbogen) -> alphamerge -> overlay
Lichtlinien entlang einer gezeichneten Linie: Streifen L×T, mit `remap` gebogen (wie der Visualizer).
Fließen + 3D-Kamerafahrt: `displace` mit Verschiebe-Karten (Rauschen bzw. Tiefenkarte der KI) in RGB (gbrp).
Kamera Zoom/Schwenk: `perspective` (pixelgenau weich, kein Ruckeln wie bei zoompan).
"""
import math
import random
import re
import threading
from pathlib import Path

try:
    import numpy as np
    import cv2
except Exception:  # noqa: BLE001
    np = cv2 = None

EFFECTS = [
    ('none', 'Kein Effekt', 'Aus', 'Das Bild bleibt, wie es ist.'),
    ('streaks', 'Lichtlinien', 'Linien', 'Leuchtende Linien ziehen durchs Bild – oder genau entlang deiner gezeichneten Linie bzw. deines Rings.'),
    ('sparks', 'Funken', 'Funken', 'Glühende Funken steigen auf und flackern.'),
    ('glitter', 'Glitzern', 'Glitzer', 'Kleine Lichtsterne funkeln an Ort und Stelle.'),
    ('bokeh', 'Lichtkreise', 'Bokeh', 'Weiche, unscharfe Lichtkreise schweben langsam – in den Farben des Bildes.'),
    ('dust', 'Schwebeteilchen', 'Staub', 'Feiner Staub schwebt schimmernd durchs Licht.'),
    ('snow', 'Schnee', 'Schnee', 'Schneeflocken fallen in drei Tiefen.'),
    ('rain', 'Regen', 'Regen', 'Regenfäden fallen schräg durchs Bild.'),
    ('fog', 'Nebel', 'Nebel', 'Weicher Nebel zieht langsam vorbei.'),
    ('flow', 'Fließen', 'Fließen', 'Die markierte Stelle bewegt sich wie Wasser oder flirrende Luft.'),
    ('embers', 'Glut & Asche', 'Glut', 'Orange Glut und Asche steigen langsam auf.'),
    ('confetti', 'Konfetti', 'Konfetti', 'Buntes Konfetti rieselt durchs Bild – mit „Regenbogen“-Farben am schönsten.'),
    ('petals', 'Blütenblätter', 'Blüten', 'Zarte Blütenblätter segeln schräg herab.'),
    ('bubbles', 'Seifenblasen', 'Blasen', 'Schimmernde Seifenblasen steigen auf.'),
    ('stars', 'Sternenhimmel', 'Sterne', 'Viele kleine Sterne funkeln im Hintergrund.'),
    ('hearts', 'Herzen', 'Herzen', 'Kleine Herzen schweben nach oben.'),
    ('notes', 'Musiknoten', 'Noten', 'Musiknoten schweben nach oben.'),
    ('heat', 'Hitzeflimmern', 'Flimmern', 'Die Luft flirrt wie über heißem Asphalt – am besten auf einer markierten Fläche.'),
    ('waves', 'Wasserwellen', 'Wellen', 'Das Bild wellt sich wie auf einer Wasserfläche – am besten auf einer markierten Fläche.'),
]
LIVE_KINDS = [
    ('breathe', 'Atmen', 'Ganz leichtes Ein- und Ausatmen.'),
    ('look', 'Blick wandert', 'Der Bereich wandert langsam hin und her – für Augen oder Blick.'),
    ('blink', 'Blinzeln', 'Alle paar Sekunden ein kurzes Blinzeln.'),
    ('sway', 'Kopf wiegen', 'Leichtes Kippen nach links und rechts.'),
    ('float', 'Schweben', 'Sanft auf und ab.'),
]
LIVE_IDS = [k[0] for k in LIVE_KINDS]
MAX_LIVES = 8
FLOW_FX = ('flow', 'heat', 'waves')            # Verzerr-Effekte (displace) – keine Partikel
LOOKS = [
    ('none', 'Kein Look', 'Aus', 'Das Bild bleibt, wie es ist.'),
    ('pulse', 'Takt-Puls', 'Puls', 'Das Bild leuchtet auf und wird bunter – genau auf jeden Schlag.'),
    ('flash', 'Blitz im Takt', 'Blitz', 'Kurzes Aufhellen auf den Schlag – weich oder hart.'),
    ('glitch', 'Glitch', 'Glitch', 'Die Farbkanäle verrutschen kurz auf den Schlag – gut für Drops.'),
    ('leaks', 'Lichtlecks', 'Lichtlecks', 'Warme Lichtflecken wandern über das Bild, wie bei alten Filmkameras.'),
    ('vignette', 'Vignette atmet', 'Vignette', 'Dunkle Bildränder pulsieren langsam.'),
    ('grain', 'Film-Körnung', 'Körnung', 'Feine Filmkörnung mit leichtem Flimmern.'),
    ('vhs', 'Retro-VHS', 'VHS', 'Rauschen, Farbsäume und kräftige Farben wie auf alten Videokassetten.'),
    ('hue', 'Farbspiel', 'Farbspiel', 'Die Farben des Bildes wandern langsam durch den Farbkreis.'),
]
LOOK_IDS = [l[0] for l in LOOKS]
BEAT_LOOKS = ('pulse', 'flash', 'glitch')
EFFECT_IDS = [e[0] for e in EFFECTS]
CAMS = [('none', 'Ruhig', 'Das Bild steht still.'),
        ('zoom', 'Sanfter Zoom', 'Langsames Heran- und Wegzoomen.'),
        ('pan', 'Langsamer Schwenk', 'Die Kamera gleitet sanft hin und her.'),
        ('depth', '3D-Kamerafahrt (KI)', 'Die KI erkennt, was vorne und hinten ist – Vordergrund bewegt sich stärker als der Hintergrund.'),
        ('zoomout', 'Zoom heraus', 'Beginnt nah und zieht langsam heraus.'),
        ('panv', 'Schwenk hoch/runter', 'Die Kamera gleitet sanft nach oben und unten.'),
        ('drift', 'Sanftes Kreisen', 'Die Kamera driftet in einem weichen Kreis um die Mitte.'),
        ('shake', 'Handkamera', 'Leichtes Wackeln wie aus der Hand gefilmt.'),
        ('beatzoom', 'Takt-Zoom', 'Das Bild zoomt bei jedem Schlag kurz heran und federt zurück.'),
        ('mix', 'Sanft gemischt', 'Zoom und Schwenk mischen sich langsam – wirkt immer lebendig.')]
CAM_IDS = [c[0] for c in CAMS]
COLOR_MODES = ('auto', 'solid', 'rainbow')
RAINBOW = ['#ff3b3b', '#ff9f1c', '#ffe14d', '#3ddc84', '#2ec5ff', '#5b6cff', '#c04dff']

DEFAULTS = {
    'fx': 'none', 'fxColorMode': 'auto', 'fxColor': '#ffd27a', 'fxAmount': 50, 'fxSpeed': 50, 'fxSize': 50, 'fxAlpha': 85,
    'fxAngle': -20, 'fxBeat': True, 'fxSeed': 11,
    'cam': 'none', 'camAmount': 50, 'camSpeed': 40,
    'look': 'none', 'lookAmount': 50, 'lookSpeed': 50, 'camSmooth': False, 'lives': [],
    # Wo der Effekt wirkt (gilt nur für dieses Video / Projekt, nicht für Vorlagen)
    'fxArea': 'full', 'fxMask': '', 'fxPath': [], 'fxClosed': False, 'fxThick': 8.0, 'fxFeather': 1.0,
    'fxX': 0.0, 'fxY': 0.0, 'fxW': 100.0, 'fxH': 100.0,
    # Wo die Kamera-Bewegung wirkt (eigener Bereich, unabhängig vom Effekt)
    'camArea': 'full', 'camMask': '', 'camPath': [], 'camClosed': False, 'camThick': 8.0, 'camFeather': 1.0,
    'camX': 0.0, 'camY': 0.0, 'camW': 100.0, 'camH': 100.0,
}
AREA_SUF = ('Area', 'Mask', 'Path', 'Closed', 'Thick', 'Feather', 'X', 'Y', 'W', 'H')


def sub(s, p):
    """Bereich mit Vorsilbe p (z. B. 'cam') als fx-Bereich lesen, damit area()/Masken wiederverwendet werden."""
    d = dict(s)
    for k in AREA_SUF:
        d['fx' + k] = s[p + k]
    return d
MARK_KEYS = ('lives', 'fxArea', 'fxMask', 'fxPath', 'fxClosed', 'fxThick', 'fxFeather', 'fxX', 'fxY', 'fxW', 'fxH',
             'camArea', 'camMask', 'camPath', 'camClosed', 'camThick', 'camFeather', 'camX', 'camY', 'camW', 'camH')
LIMITS = {'fxAmount': (1, 100), 'fxSpeed': (1, 100), 'fxSize': (1, 100), 'fxAlpha': (5, 100), 'fxAngle': (-75, 75),
          'fxSeed': (0, 999999), 'camAmount': (1, 100), 'camSpeed': (1, 100), 'lookAmount': (1, 100), 'lookSpeed': (1, 100), 'fxThick': (2, 40), 'fxFeather': (0, 5),
          'fxX': (0, 98), 'fxY': (0, 98), 'fxW': (2, 100), 'fxH': (2, 100),
          'camThick': (2, 40), 'camFeather': (0, 5), 'camX': (0, 98), 'camY': (0, 98), 'camW': (2, 100), 'camH': (2, 100)}
HEX = re.compile(r'#[0-9a-fA-F]{6}')


def clean(s, out):
    for k, v in DEFAULTS.items():
        val = (s or {}).get(k, v)
        if k == 'lives':
            items = []
            for q in (val if isinstance(val, list) else [])[:MAX_LIVES]:
                try:
                    kind = q.get('kind') if q.get('kind') in LIVE_IDS else 'breathe'
                    w = min(max(float(q.get('w', 20)), 2.0), 100.0)
                    h = min(max(float(q.get('h', 15)), 2.0), 100.0)
                    items.append({'kind': kind, 'x': min(max(float(q.get('x', 40)), 0.0), 100.0 - w), 'y': min(max(float(q.get('y', 40)), 0.0), 100.0 - h),
                                  'w': w, 'h': h, 'amount': int(min(max(float(q.get('amount', 40)), 1), 100)), 'speed': int(min(max(float(q.get('speed', 40)), 1), 100))})
                except (TypeError, ValueError, AttributeError):
                    pass
            out[k] = items
            continue
        if k in ('fxPath', 'camPath'):
            pts = []
            for q in (val if isinstance(val, list) else [])[:400]:
                try:
                    pts.append([min(max(float(q[0]), -0.2), 1.2), min(max(float(q[1]), -0.2), 1.2)])
                except (TypeError, ValueError, IndexError):
                    pass
            val = pts
        elif k in ('fx', 'fxColorMode', 'fxColor', 'cam', 'fxArea', 'fxMask', 'camArea', 'camMask', 'look'):
            val = str(val or '')
        elif isinstance(v, bool):
            val = bool(val)
        elif k in LIMITS:
            try:
                val = float(val)
            except (TypeError, ValueError):
                val = v
            lo, hi = LIMITS[k]
            val = min(max(val, lo), hi)
            if isinstance(v, int) and not isinstance(v, bool):
                val = int(round(val))
        out[k] = val
    if out['fx'] not in EFFECT_IDS:
        out['fx'] = 'none'
    if out['cam'] not in CAM_IDS:
        out['cam'] = 'none'
    out['camSmooth'] = bool(out.get('camSmooth')) and out['cam'] == 'depth'
    if out['look'] not in LOOK_IDS:
        out['look'] = 'none'
    if out['fxColorMode'] not in COLOR_MODES:
        out['fxColorMode'] = 'auto'
    if not HEX.fullmatch(out['fxColor']):
        out['fxColor'] = DEFAULTS['fxColor']
    if out['fxArea'] not in ('full', 'mask', 'path'):
        out['fxArea'] = 'full'
    if not re.fullmatch(r'[0-9a-f]{0,32}', out['fxMask']):
        out['fxMask'] = ''
    if out['fxArea'] == 'mask' and not out['fxMask']:
        out['fxArea'] = 'full'
    if out['fxArea'] == 'path' and len(out['fxPath']) < 2:
        out['fxArea'] = 'full'
    out['fxW'] = min(out['fxW'], 100 - out['fxX'])
    out['fxH'] = min(out['fxH'], 100 - out['fxY'])
    if out['camArea'] not in ('full', 'mask', 'path'):
        out['camArea'] = 'full'
    if not re.fullmatch(r'[0-9a-f]{0,32}', out['camMask']):
        out['camMask'] = ''
    if out['camArea'] == 'mask' and not out['camMask']:
        out['camArea'] = 'full'
    if out['camArea'] == 'path' and len(out['camPath']) < 2:
        out['camArea'] = 'full'
    if out['cam'] == 'none':
        out['camArea'] = 'full'
    out['camW'] = min(out['camW'], 100 - out['camX'])
    out['camH'] = min(out['camH'], 100 - out['camY'])
    return out


def active(s):
    return s.get('fx', 'none') != 'none' or s.get('cam', 'none') != 'none' or s.get('look', 'none') != 'none' or bool(s.get('lives'))


def even(v):
    return max(2, int(v) // 2 * 2)


# ---------- Farben aus dem Bild ----------
def hexc(c):
    return '#%02x%02x%02x' % tuple(int(max(0, min(255, round(v)))) for v in c)


def rgb(h):
    return [int(h[i:i + 2], 16) for i in (1, 3, 5)]


def mix(a, b, k):
    return [x * (1 - k) + y * k for x, y in zip(a, b)]


def image_colors(img_path):
    """3–4 kräftige Farben + mittlere Farbe aus dem Bild (für „Farben aus dem Bild“)."""
    try:
        img = cv2.imdecode(np.fromfile(str(img_path), np.uint8), cv2.IMREAD_COLOR)
        small = cv2.resize(img, (64, 64), interpolation=cv2.INTER_AREA)
    except Exception:  # noqa: BLE001
        return ['#f5b544', '#ff5fa2', '#7cc8ff'], '#c8b8a0'
    rgbimg = cv2.cvtColor(small, cv2.COLOR_BGR2RGB).reshape(-1, 3).astype(np.float32)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(np.float32)
    avg = hexc(rgbimg.mean(0))
    vivid = rgbimg[(hsv[:, 1] > 80) & (hsv[:, 2] > 110)]
    if len(vivid) < 24:
        vivid = rgbimg[hsv[:, 2] > 90]
    if len(vivid) < 8:
        return ['#f5b544', '#ff5fa2', '#7cc8ff'], avg
    k = min(4, len(vivid) // 6)
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    cv2.setRNGSeed(5)
    _, lab, cen = cv2.kmeans(vivid, k, None, crit, 3, cv2.KMEANS_PP_CENTERS)
    order = np.argsort(-np.bincount(lab.ravel(), minlength=k))
    cols = []
    for i in order:
        c = cen[i]
        h, s, v = cv2.cvtColor(np.uint8([[c]]), cv2.COLOR_RGB2HSV)[0, 0]
        c = cv2.cvtColor(np.uint8([[[h, max(s, 150), max(v, 220)]]]), cv2.COLOR_HSV2RGB)[0, 0]  # etwas leuchtender
        cols.append(hexc(c))
    return cols[:4] if len(cols) > 1 else cols * 2, avg


def palette(s, img_colors):
    fx = s['fx']
    if s['fxColorMode'] == 'solid':
        return [s['fxColor'], s['fxColor']]
    if s['fxColorMode'] == 'rainbow':
        return RAINBOW
    cols, avg = img_colors
    white = [255, 255, 255]
    if fx in ('snow', 'rain', 'fog', 'dust'):
        a = mix(rgb(avg), white, 0.78 if fx != 'dust' else 0.6)
        b = mix(rgb(cols[0]), white, 0.7)
        return [hexc(a), hexc(b)]
    if fx == 'sparks':
        def hue_dist(c):
            h = int(cv2.cvtColor(np.uint8([[rgb(c)]]), cv2.COLOR_RGB2HSV)[0, 0, 0])
            return abs((h + 15) % 180 - 25)                      # Abstand zu Orange
        warm = sorted(cols, key=hue_dist)[0]
        return [hexc(mix(rgb(warm), [255, 150, 40], 0.55)), hexc(mix(rgb(warm), [255, 236, 170], 0.6))]
    return cols


# ---------- Leben im Bild (mehrere Stellen) ----------
def life_boxes(s, W, H):
    """Je Stelle: Ausschnitt (mit Rand) in Pixeln + Art/Stärke/Tempo."""
    out = []
    for q in s.get('lives') or []:
        rx, ry, rw, rh = q['x'] / 100 * W, q['y'] / 100 * H, q['w'] / 100 * W, q['h'] / 100 * H
        mx, my = rw * 0.3, rh * 0.3
        x0, y0 = max(0, int(rx - mx)), max(0, int(ry - my))
        x1, y1 = min(W, int(rx + rw + mx)), min(H, int(ry + rh + my))
        cw, ch = even(max(x1 - x0, 8)), even(max(y1 - y0, 8))
        cw, ch = min(cw, W - W % 2), min(ch, H - H % 2)
        x0, y0 = min(x0, W - cw), min(y0, H - ch)
        out.append({'x': x0, 'y': y0, 'w': cw, 'h': ch, 'kind': q['kind'], 'amount': q['amount'], 'speed': q['speed'],
                    'cx': (rx + rw / 2 - x0) / cw, 'cy': (ry + rh / 2 - y0) / ch, 'rx': rw / 2 / cw, 'ry': rh / 2 / ch})
    return out


def life_mask(b):
    """Weich auslaufende Ellipse (Gestalt der markierten Stelle) in Größe des Ausschnitts."""
    yy, xx = np.mgrid[0:b['h'], 0:b['w']].astype(np.float32)
    d = np.sqrt(((xx / b['w'] - b['cx']) / max(b['rx'], 1e-3)) ** 2 + ((yy / b['h'] - b['cy']) / max(b['ry'], 1e-3)) ** 2)
    m = np.clip((1.0 - d) / 0.45, 0, 1)
    return (m * m * (3 - 2 * m) * 255).astype(np.uint8)


# ---------- Bereich ----------
def area(s, W, H):
    """(ox, oy, bw, bh) des Effekt-Bereichs in Pixeln."""
    if s['fxArea'] == 'mask':
        bw, bh = even(W * s['fxW'] / 100), even(H * s['fxH'] / 100)
        return min(int(W * s['fxX'] / 100), W - bw), min(int(H * s['fxY'] / 100), H - bh), bw, bh
    if s['fxArea'] == 'path':
        t = thick_px(s, H)
        xs = [min(max(q[0], 0), 1) * W for q in s['fxPath']]
        ys = [min(max(q[1], 0), 1) * H for q in s['fxPath']]
        x0, y0 = max(0, int(min(xs) - t * 1.5)), max(0, int(min(ys) - t * 1.5))
        x1, y1 = min(W, int(max(xs) + t * 1.5)), min(H, int(max(ys) + t * 1.5))
        bw, bh = even(max(x1 - x0, 8)), even(max(y1 - y0, 8))
        return min(x0, W - bw), min(y0, H - bh), bw, bh
    return 0, 0, W, H


def thick_px(s, H):
    return max(4, int(H * s['fxThick'] / 100))


def path_band_mask(s, W, H, ox, oy, bw, bh):
    """Für Effekte (außer Lichtlinien) auf einer Linie: breites Band entlang der Linie als Maske."""
    m = np.zeros((bh, bw), np.uint8)
    pts = np.array([[q[0] * W - ox, q[1] * H - oy] for q in s['fxPath']], np.int32)
    cv2.polylines(m, [pts], bool(s['fxClosed']), 255, thickness=max(2, thick_px(s, H) * 2), lineType=cv2.LINE_AA)
    return cv2.GaussianBlur(m, (0, 0), max(1.0, thick_px(s, H) * 0.35))


# ---------- nahtlose Felder zeichnen ----------
def stamp(c, cx, cy, patch, wrap=True, wrap_y=None):
    """patch (h×w float) mit Mitte bei (cx, cy) per Maximum eintragen – an den Rändern umlaufend (nahtlos)."""
    H, W = c.shape
    ph, pw = patch.shape
    x0, y0 = int(round(cx - pw / 2)), int(round(cy - ph / 2))
    wy = wrap if wrap_y is None else wrap_y
    offs = [(dx, dy) for dx in ((-W, 0, W) if wrap else (0,)) for dy in ((-H, 0, H) if wy else (0,))]
    for dx, dy in offs:
        xa, ya = x0 + dx, y0 + dy
        if xa >= W or ya >= H or xa + pw <= 0 or ya + ph <= 0:
            continue
        sx, sy = max(0, -xa), max(0, -ya)
        ex, ey = min(pw, W - xa), min(ph, H - ya)
        sub = c[ya + sy:ya + ey, xa + sx:xa + ex]
        np.maximum(sub, patch[sy:ey, sx:ex], out=sub)


def dot(r, soft=1.0):
    R = max(1, int(math.ceil(r * 2.6)))
    y, x = np.mgrid[-R:R + 1, -R:R + 1].astype(np.float32)
    d = np.sqrt(x * x + y * y)
    core = np.clip(1.0 - d / max(r, 0.6), 0, 1) ** 1.5
    halo = np.exp(-(d * d) / (2 * (r * 1.1 * soft) ** 2)) * 0.55
    return np.maximum(core, halo)


def disc(r, edge=0.18, ring=0.25):
    R = int(math.ceil(r * 1.08)) + 2
    y, x = np.mgrid[-R:R + 1, -R:R + 1].astype(np.float32)
    d = np.sqrt(x * x + y * y) / r
    body = np.clip((1 - d) / edge, 0, 1)
    rim = np.exp(-((d - 0.93) ** 2) / 0.004) * ring
    return np.clip(body * (0.62 + 0.38 * d) + rim, 0, 1)


def star(r):
    p = dot(r * 0.8)
    R = p.shape[0] // 2
    L = int(r * 4)
    big = np.zeros((2 * L + 1, 2 * L + 1), np.float32)
    c = L
    big[c - R:c + R + 1, c - R:c + R + 1] = p
    t = np.arange(-L, L + 1, dtype=np.float32)
    fall = np.exp(-np.abs(t) / (r * 1.1)) * 0.9
    big[c, :] = np.maximum(big[c, :], fall)
    big[:, c] = np.maximum(big[:, c], fall)
    if r > 2:
        big[c - 1:c + 2, :] = np.maximum(big[c - 1:c + 2, :], fall * 0.45)
        big[:, c - 1:c + 2] = np.maximum(big[:, c - 1:c + 2], (fall * 0.45)[:, None])
    return big


def segment(length, width, angle, tail=1.6, both=False):
    """Leuchtender Strich (Kopf hell, Schweif läuft aus) in Richtung angle (Grad, 0 = nach rechts)."""
    a = math.radians(angle)
    ux, uy = math.cos(a), math.sin(a)
    R = int(length / 2 + width * 3) + 2
    y, x = np.mgrid[-R:R + 1, -R:R + 1].astype(np.float32)
    t = (x * ux + y * uy) / length + 0.5            # 0 = Schweif, 1 = Kopf
    d = -x * uy + y * ux
    inside = (t >= 0) & (t <= 1)
    prof = np.exp(-(d * d) / (2 * max(width, 0.5) ** 2))
    along = np.clip(t, 0, 1) ** tail if not both else np.sin(np.clip(t, 0, 1) * math.pi)
    return np.where(inside, prof * along, 0).astype(np.float32)


def _blur(a, sig):
    return cv2.GaussianBlur(a, (0, 0), sig) if sig > 0 else a


def heart(r):
    R = int(r * 1.7) + 3
    y, x = np.mgrid[-R:R + 1, -R:R + 1].astype(np.float32)
    x = x / (r * 1.25)
    y = -(y - r * 0.12) / (r * 1.25)
    f = (x * x + y * y - 1) ** 3 - x * x * y ** 3
    body = np.clip(-f * 6, 0, 1)
    return np.clip(np.maximum(body * 0.85, _blur(body, max(0.8, r * 0.25)) * 1.1), 0, 1)


def note(r):
    S = int(r * 4) | 1
    c = np.zeros((S, S), np.uint8)
    hx, hy = int(S * 0.38), int(S * 0.76)
    cv2.ellipse(c, (hx, hy), (max(2, int(r * 0.75)), max(2, int(r * 0.55))), -20, 0, 360, 255, -1, cv2.LINE_AA)
    sx = hx + max(2, int(r * 0.68))
    cv2.line(c, (sx, hy), (sx, int(S * 0.14)), 255, max(1, int(r * 0.2)), cv2.LINE_AA)
    pts = np.array([[sx, int(S * 0.14)], [sx + int(r * 1.0), int(S * 0.3)], [sx + int(r * 0.9), int(S * 0.5)], [sx + int(r * 0.35), int(S * 0.34)]], np.int32)
    cv2.fillConvexPoly(c, pts, 255, cv2.LINE_AA)
    a = c.astype(np.float32) / 255
    return np.clip(np.maximum(a * 0.9, _blur(a, max(0.8, r * 0.22)) * 1.2), 0, 1)


def petal(r, angle):
    S = int(r * 3) | 1
    c = np.zeros((S, S), np.uint8)
    cv2.ellipse(c, (S // 2, S // 2), (max(2, int(r * 1.0)), max(1, int(r * 0.5))), angle, 0, 360, 255, -1, cv2.LINE_AA)
    a = c.astype(np.float32) / 255
    return np.clip(np.maximum(a * 0.9, _blur(a, max(0.7, r * 0.2)) * 1.1), 0, 1)


def paper(r, angle, ratio=0.45):
    S = int(r * 3) | 1
    c = np.zeros((S, S), np.uint8)
    box = cv2.boxPoints(((S / 2, S / 2), (max(2.0, r * 1.5), max(1.5, r * 1.5 * ratio)), angle)).astype(np.int32)
    cv2.fillConvexPoly(c, box, 255, cv2.LINE_AA)
    a = c.astype(np.float32) / 255
    return np.clip(np.maximum(a * 0.92, _blur(a, max(0.6, r * 0.12)) * 1.1), 0, 1)


def bubble(r):
    R = int(r * 1.12) + 3
    y, x = np.mgrid[-R:R + 1, -R:R + 1].astype(np.float32)
    d = np.sqrt(x * x + y * y) / r
    rim = np.exp(-((d - 0.94) ** 2) / 0.006)
    body = np.clip((1 - d) / 0.1, 0, 1) * 0.1
    sh = np.exp(-(((x + r * 0.38) ** 2 + (y + r * 0.42) ** 2) / (2 * (r * 0.16) ** 2))) * 0.95
    return np.clip(rim * 0.8 + body + sh, 0, 1)


def noise(h, w, cells, rng, contrast=1.0):
    """Weiches, nahtlos kachelbares Rauschen 0..1 (cells = Anzahl Wolken quer)."""
    gw = max(2, int(cells))
    gh = max(2, int(round(cells * h / max(w, 1))))
    g = rng.random((gh, gw)).astype(np.float32)
    big = np.tile(g, (3, 3))
    up = cv2.resize(big, (w * 3, h * 3), interpolation=cv2.INTER_CUBIC)[h:2 * h, w:2 * w]
    up = (up - up.min()) / max(1e-6, up.max() - up.min())
    if contrast != 1.0:
        up = np.clip((up - 0.5) * contrast + 0.5, 0, 1)
    return up


def to8(a):
    return (np.clip(a, 0, 1) * 255).astype(np.uint8)


def unit(H):
    return H / 1080.0


def build_layers(s, bw, bh, H, fps, rng):
    """Liefert (Liste von Graustufen-Ebenen, Liste von (op, h_speed, v_speed)) für Partikel-Effekte.
    Geschwindigkeiten als Anteil der Ebenen-Breite/-Höhe pro Videobild (für den scroll-Filter)."""
    fx = s['fx']
    u = unit(H)
    amt = s['fxAmount'] / 50.0
    size = 0.4 + s['fxSize'] / 50.0 * 0.6          # 0,4 … 1,6
    spd = 0.15 + s['fxSpeed'] / 50.0                # 0,17 … 2,15
    mp = bw * bh / 1e6 / (u * u)            # Fläche in „1080p-Megapixeln“: gleiche Menge bei jeder Auflösung (auch Vorschau)
    layers, ops = [], []

    def vel(px_per_sec, ang):
        """Bewegung in Richtung ang (0° = rechts, 90° = nach unten) -> scroll-Werte
        (scroll: positiv = Inhalt wandert nach links bzw. oben)."""
        a = math.radians(ang)
        return (-px_per_sec * math.cos(a) / fps / bw, -px_per_sec * math.sin(a) / fps / bh)

    def field():
        return np.zeros((bh, bw), np.float32)
    if fx in ('sparks', 'snow', 'dust', 'bokeh'):
        cfg = {
            # (Anzahl pro MP, Radius px@1080, Helligkeit, Geschwindigkeit px/s@1080, Richtung°)  für fern/mittel/nah
            'sparks': [(150, 1.6, .8, 120, -88), (70, 2.4, .95, 210, -85), (24, 3.5, 1.0, 330, -82)],
            'snow': [(170, 1.3, .55, 45, 98), (70, 2.4, .8, 85, 100), (16, 4.6, .95, 150, 104)],
            'dust': [(190, 1.2, .62, 14, 20), (90, 1.9, .8, 22, 12), (26, 2.8, .95, 34, 30)],
            'bokeh': [(10, 26, .32, 10, -85), (5, 44, .42, 16, -80), (2, 70, .5, 24, -95)],
        }[fx]
        for n, r, br, v, ang in cfg:
            f = field()
            count = max(3, int(n * mp * amt))
            rr = r * u * size
            for _ in range(count):
                rad = rr * (0.6 + rng.random() * 0.8)
                if fx == 'bokeh':
                    p = disc(rad)
                elif fx == 'sparks':                          # Funke mit kurzer Leuchtspur nach unten
                    p = segment(rad * (5 + rng.random() * 5), rad * 0.55, ang + (rng.random() - .5) * 14, tail=1.3)
                else:
                    p = dot(rad, 1.4 if fx == 'snow' and r > 3 else 1.0)
                stamp(f, rng.random() * bw, rng.random() * bh, p * (br * (0.7 + rng.random() * 0.3)))
            if fx == 'snow' and r > 3:
                f = cv2.GaussianBlur(f, (0, 0), 1.2 * u * size)
            if fx == 'sparks':
                f = np.maximum(f, cv2.GaussianBlur(f, (0, 0), 3 * u * size) * 1.4)     # Glühen
            layers.append(f)
            ops.append(('lighten',) + vel(v * u * spd, ang))
        ops[0] = ('base',) + ops[0][1:]
        if fx == 'sparks':                         # Flackern + nach oben ausblenden
            n = 0.45 + 0.55 * noise(bh, bw, max(4, bw / (90 * u)), rng, 1.8)
            layers.append(n)
            ops.append(('multiply', 0.0, 260 * u * spd / fps / bh))
            g = np.linspace(0.15, 1.0, bh, dtype=np.float32)[:, None] ** 0.7 * np.ones((1, bw), np.float32)
            layers.append(g)
            ops.append(('multiply', 0.0, 0.0))
        if fx == 'dust':                           # Schimmern wie Staub im Lichtstrahl
            layers.append(np.clip(0.3 + noise(bh, bw, 5, rng, 1.6), 0, 1))
            ops.append(('multiply', 18 * u * spd / fps / bw, 0.0))
    elif fx in ('embers', 'confetti', 'petals', 'bubbles', 'stars', 'hearts', 'notes'):
        cfg = {
            'embers': [(60, 2.2, .85, 70, -88), (28, 3.4, .95, 120, -84), (9, 5.0, 1.0, 190, -80)],
            'confetti': [(40, 5.0, .8, 140, 95), (18, 8.0, .9, 230, 100), (7, 12.0, 1.0, 330, 92)],
            'petals': [(30, 7.0, .8, 60, 70), (14, 11.0, .9, 95, 75), (5, 17.0, 1.0, 140, 72)],
            'bubbles': [(14, 12.0, .55, 38, -86), (6, 22.0, .7, 60, -84), (2, 38.0, .85, 85, -88)],
            'stars': [(120, 1.1, .7, 3, 0), (50, 1.9, .85, 5, 0), (14, 3.0, 1.0, 8, 0)],
            'hearts': [(14, 9.0, .7, 55, -88), (7, 15.0, .85, 85, -86), (3, 24.0, 1.0, 120, -84)],
            'notes': [(14, 11.0, .7, 50, -88), (7, 17.0, .85, 80, -86), (3, 27.0, 1.0, 115, -84)],
        }[fx]
        for n, r, br, v, ang in cfg:
            f = field()
            count = max(3, int(n * mp * amt))
            rr = r * u * size
            for _ in range(count):
                rad = rr * (0.7 + rng.random() * 0.6)
                if fx == 'embers':
                    p = dot(rad, 1.6)
                elif fx == 'confetti':
                    p = paper(rad, rng.random() * 180)
                elif fx == 'petals':
                    p = petal(rad, ang + (rng.random() - .5) * 90)
                elif fx == 'bubbles':
                    p = bubble(rad)
                elif fx == 'stars':
                    p = star(rad * 1.5) if r > 2.5 else dot(rad)
                elif fx == 'hearts':
                    p = heart(rad)
                else:
                    p = note(rad)
                stamp(f, rng.random() * bw, rng.random() * bh, p * (br * (0.7 + rng.random() * 0.3)))
            if fx == 'embers':
                f = np.maximum(f, cv2.GaussianBlur(f, (0, 0), 3.5 * u * size) * 1.5)
            layers.append(f)
            ops.append(('lighten',) + vel(v * u * spd, ang))
        ops[0] = ('base',) + ops[0][1:]
        if fx == 'embers':                          # Glühen flackert, nach oben ausblenden
            layers.append(0.4 + 0.6 * noise(bh, bw, max(4, bw / (80 * u)), rng, 1.8))
            ops.append(('multiply', 0.0, 220 * u * spd / fps / bh))
            g = np.linspace(0.1, 1.0, bh, dtype=np.float32)[:, None] ** 0.8 * np.ones((1, bw), np.float32)
            layers.append(g)
            ops.append(('multiply', 0.0, 0.0))
        elif fx == 'stars':                         # Funkeln
            layers.append(np.clip(0.15 + noise(bh, bw, max(8, bw / (70 * u)), rng, 2.2), 0, 1))
            ops.append(('multiply', 30 * u * spd / fps / bw, 18 * u * spd / fps / bh))
        elif fx == 'bubbles':                       # sanft hin und her
            pass
    elif fx == 'glitter':
        f = field()
        for _ in range(max(6, int(70 * mp * amt))):
            stamp(f, rng.random() * bw, rng.random() * bh, star((3.2 + rng.random() * 5.0) * u * size) * (0.75 + rng.random() * 0.25))
        layers.append(f)
        ops.append(('base', 0.0, 0.0))
        layers.append(np.clip(noise(bh, bw, max(6, bw / (110 * u)), rng, 2.0) * 1.15, 0, 1))
        ops.append(('multiply', 70 * u * spd / fps / bw, 40 * u * spd / fps / bh))
    elif fx == 'rain':
        ang = 90 + s['fxAngle'] * 0.5
        for n, ln, wd, br, v in [(240, 34, 0.6, .4, 900), (110, 60, 0.9, .6, 1400), (30, 110, 1.4, .75, 2100)]:
            f = field()
            p = segment(ln * u * size, wd * u * size, ang, both=True)
            for _ in range(max(4, int(n * mp * amt))):
                stamp(f, rng.random() * bw, rng.random() * bh, p * br * (0.6 + rng.random() * 0.4))
            layers.append(f)
            ops.append(('lighten',) + vel(v * u * spd, ang))
        ops[0] = ('base',) + ops[0][1:]
    elif fx == 'fog':
        for cells, v, k in [(3, 18, 1.0), (6, -30, 0.8)]:
            n = np.clip((noise(bh, bw, cells * max(1.0, bw / bh), rng, 1.4) - 0.3) * 1.45, 0, 1) * k
            layers.append(np.clip(n * (0.22 + amt * 0.22), 0, 1))
            ops.append(('screen', v * u * spd / fps / bw, 0.0))
        ops[0] = ('base',) + ops[0][1:]
    elif fx == 'streaks':                         # Lichtlinien quer durchs Bild (Richtung = Winkel)
        ang = float(s['fxAngle'])
        for n, ln, wd, br, v in [(14, 260, 1.4, .55, 420), (7, 420, 2.4, .85, 700)]:
            f = field()
            p = segment(ln * u * size, wd * u * size, ang, tail=1.8)
            for _ in range(max(2, int(n * mp * amt))):
                stamp(f, rng.random() * bw, rng.random() * bh, p * br)
            f = np.maximum(f, cv2.GaussianBlur(f, (0, 0), 4 * u * size) * 0.8)   # Leuchten
            layers.append(f)
            ops.append(('lighten',) + vel(v * u * spd, ang))
        ops[0] = ('base',) + ops[0][1:]
    return [to8(l) for l in layers], ops


def strip_layer(s, L, T, H, fps, rng, closed=False):
    """Lichtlinien entlang eines Pfads: gerader Streifen L×T mit wandernden Leuchtstrichen.
    Die Linie selbst ist die UNTERSTE Zeile des Streifens (remap spiegelt den Streifen auf beide Seiten)."""
    u = unit(H)
    size = 0.4 + s['fxSize'] / 50.0 * 0.6
    spd = 0.15 + s['fxSpeed'] / 50.0
    f = np.zeros((T, L), np.float32)
    n = max(2, int(L / (200 * u) * s['fxAmount'] / 50))
    p = segment(min(L * 0.45, 240 * u * size), max(1.2, 2.2 * u * size, T * 0.07), 0, tail=1.8)
    for k in range(n):
        x = (k + rng.random() * 0.6) * L / n
        stamp(f, x, T - 1, p * (0.75 + rng.random() * 0.25), wrap=True, wrap_y=False)
    glow = cv2.GaussianBlur(np.vstack([f, f[::-1]]), (0, 0), max(1.5, T * 0.22))[:T] * 1.6   # Leuchten (gespiegelt berechnet)
    f = np.maximum(f, glow)
    if not closed:                                  # an den Linienenden weich ausblenden (keine Bögen)
        e = max(4, int(L * 0.04))
        ramp = np.ones(L, np.float32)
        ramp[:e] = np.linspace(0, 1, e)
        ramp[-e:] = np.linspace(1, 0, e)
        f *= ramp[None, :]
    return to8(f), -(420 * u * spd) / fps / L


# ---------- Tiefen-KI (Depth Anything V2 Small) ----------
class Depth:
    def __init__(self, folder):
        self.folder = Path(folder) if folder else None
        self.sess = None
        self.error = ''
        self.lock = threading.Lock()
        self.cache = {}

    def file(self):
        f = self.folder / 'depth_anything_v2_small.onnx' if self.folder else None
        return f if f and f.is_file() else None

    def available(self):
        return self.file() is not None

    def load(self):
        if self.sess is not None:
            return True
        f = self.file()
        if not f:
            return False
        try:
            import onnxruntime as ort
            prov = [p for p in ('DmlExecutionProvider', 'CUDAExecutionProvider') if p in ort.get_available_providers()] + ['CPUExecutionProvider']
            so = ort.SessionOptions()
            so.log_severity_level = 3
            try:
                self.sess = ort.InferenceSession(str(f), so, providers=prov)
            except Exception:  # noqa: BLE001
                self.sess = ort.InferenceSession(str(f), so, providers=['CPUExecutionProvider'])
            return True
        except Exception as ex:  # noqa: BLE001
            self.error = str(ex)
            self.sess = None
            return False

    def estimate(self, bgr):
        """Tiefenkarte 0..1 (1 = nah) in Bildgröße. Rückgabe (karte, 'ki'|'einfach')."""
        h, w = bgr.shape[:2]
        if self.load():
            try:
                with self.lock:
                    k = 518 / max(h, w)
                    nh, nw = max(14, int(round(h * k / 14)) * 14), max(14, int(round(w * k / 14)) * 14)
                    x = cv2.resize(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), (nw, nh), interpolation=cv2.INTER_AREA).astype(np.float32) / 255
                    x = (x - np.array([0.485, 0.456, 0.406], np.float32)) / np.array([0.229, 0.224, 0.225], np.float32)
                    x = x.transpose(2, 0, 1)[None].astype(np.float32)
                    inp = self.sess.get_inputs()[0]
                    if 'float16' in inp.type:
                        x = x.astype(np.float16)
                    d = np.squeeze(self.sess.run(None, {inp.name: x})[0]).astype(np.float32)
                lo, hi = np.percentile(d, 2), np.percentile(d, 98)
                d = np.clip((d - lo) / max(hi - lo, 1e-6), 0, 1)
                return cv2.resize(d, (w, h), interpolation=cv2.INTER_CUBIC), 'ki'
            except Exception as ex:  # noqa: BLE001
                self.error = str(ex)
        return simple_depth(bgr), 'einfach'


def simple_depth(bgr):
    """Ersatz ohne KI: unten = nah, oben = fern, scharfe/helle Motive etwas näher."""
    h, w = bgr.shape[:2]
    g = cv2.cvtColor(cv2.resize(bgr, (256, max(2, int(256 * h / w)))), cv2.COLOR_BGR2GRAY).astype(np.float32)
    detail = cv2.GaussianBlur(np.abs(cv2.Laplacian(g, cv2.CV_32F)), (0, 0), 6)
    detail /= max(detail.max(), 1e-6)
    y = np.linspace(0, 1, g.shape[0], dtype=np.float32)[:, None] * np.ones((1, g.shape[1]), np.float32)
    d = 0.65 * y + 0.35 * detail
    d = (d - d.min()) / max(d.max() - d.min(), 1e-6)
    return cv2.resize(d, (w, h), interpolation=cv2.INTER_CUBIC)


# ---------- Dateien für FFmpeg vorbereiten ----------
def prepare(s, W, H, fps, dur, workdir, tag, still_png, first_index, masks, depth=None, mark=None, img_colors=None):
    """Erzeugt die Zusatz-Dateien und liefert (Eingabedateien, info) für graph().
    workdir None = nur Platzhalter (für die Befehlsanzeige)."""
    info = {'inputs': {}, 'notes': []}
    files = []
    if not active(s):
        return files, info
    fx = s['fx']

    def add(name, kind):
        info['inputs'][kind] = '[%d:v]' % (first_index + len(files))
        files.append(name)
    cs = sub(s, 'cam')
    cm = s['cam'] != 'none' and s['camArea'] != 'full'
    lbs = life_boxes(s, W, H)
    info['lives'] = lbs
    if workdir is None or np is None:
        for i in range(len(lbs)):
            add('leben-%d.png' % i, 'life%d' % i)
        if cm:
            add('cam-maske.png', 'cammask')
        if s['cam'] == 'depth':
            add('tiefe.png', 'depth')
        if fx in FLOW_FX:
            add('fliessen.png', 'flow')
            info['flow'] = (0.0005, 0.0005)
        elif fx == 'streaks' and s['fxArea'] == 'path':
            add('linien.png', 'strip')
            add('karte-x.pgm', 'xm')
            add('karte-y.pgm', 'ym')
            info['strip'] = {'L': 1000, 'T': 40, 'speed': -0.01}
            info['area'] = (0, 0, 100, 100)
        elif fx != 'none':
            add('effekt.png', 'field')
            info['ops'] = [('base', 0, -0.002)]
        if fx not in ('none',) and s['fxArea'] != 'full' and not (fx == 'streaks' and s['fxArea'] == 'path'):
            add('effekt-maske.png', 'mask')
        info.setdefault('area', area(s, W, H))
        info['colors'] = ['#ffffff', '#ffd27a']
        return files, info
    wd = Path(workdir)
    rng = np.random.default_rng(int(s['fxSeed']) + 1)
    cols = img_colors or image_colors(still_png)
    info['colors'] = palette(s, cols) if fx != 'none' else []
    # Kamera: Tiefenkarte (klein, 3 gleiche Kanäle -> exakt in RGB)
    if s['cam'] == 'depth':
        bgr = cv2.imdecode(np.fromfile(str(still_png), np.uint8), cv2.IMREAD_COLOR)
        d, how = (depth.estimate(bgr) if depth else (simple_depth(bgr), 'einfach'))
        info['depth_method'] = how
        dw = 384 if W >= H else 216
        dh = even(dw * H / W)
        small = cv2.resize(cv2.GaussianBlur(d, (0, 0), max(1.0, min(d.shape) / 260)), (dw, dh), interpolation=cv2.INTER_AREA)
        p = wd / ('tiefe-%s.png' % tag)
        cv2.imencode('.png', to8(small))[1].tofile(str(p))
        add(str(p), 'depth')
        info['depth_size'] = (dw, dh)
    for i, b in enumerate(lbs):
        lp = wd / ('leben-%d-%s.png' % (i, tag))
        cv2.imencode('.png', life_mask(b))[1].tofile(str(lp))
        add(str(lp), 'life%d' % i)
    if cm:                                                   # Kamera nur im markierten Bereich: Maske in voller Bildgröße
        cx, cy, cw, ch = area(cs, W, H)
        mp = wd / ('cam-maske-%s.png' % tag)
        if cs['fxArea'] == 'mask':
            src = masks.get(cs['fxMask'])
            if src and Path(src).is_file() and mark:
                mark.mask_crop(src, W, H, cx, cy, cw, ch, mp, cs['fxFeather'])
                small = cv2.imdecode(np.fromfile(str(mp), np.uint8), cv2.IMREAD_GRAYSCALE)
            else:
                small = None
        else:
            small = path_band_mask(cs, W, H, cx, cy, cw, ch)
        if small is not None:
            full = np.zeros((H, W), np.uint8)
            sh, sw = small.shape[:2]
            full[cy:cy + sh, cx:cx + sw] = small[:H - cy, :W - cx]
            cv2.imencode('.png', full)[1].tofile(str(mp))
            add(str(mp), 'cammask')
    if fx == 'none':
        return files, info
    ox, oy, bw, bh = area(s, W, H)
    info['area'] = (ox, oy, bw, bh)
    if fx in FLOW_FX:
        u = unit(H)
        spd = 0.15 + s['fxSpeed'] / 50.0
        if fx == 'flow':
            cells = max(3, bw / ((40 + s['fxSize'] * 2.4) * u))
            amp = (1.5 + s['fxAmount'] / 100 * 9) * u
            nx = noise(bh, bw, cells, rng)
            ny = noise(bh, bw, cells, rng)
            info['flow'] = (34 * u * spd / fps / bw, 26 * u * spd / fps / bh)
        elif fx == 'heat':                                   # feines, schnelles Flirren nach oben
            cells = max(8, bw / ((10 + s['fxSize'] * 0.35) * u))
            amp = (0.8 + s['fxAmount'] / 100 * 4.5) * u
            nx = noise(bh, bw, cells, rng)
            ny = noise(bh, bw, cells * 0.7, rng)
            info['flow'] = (6 * u * spd / fps / bw, 150 * u * spd / fps / bh)
        else:                                                # Wellen: Sinus-Karten, ganzzahlige Wellenzahl (nahtlos)
            yy, xx = np.mgrid[0:bh, 0:bw].astype(np.float32)
            ky = max(2, int(round(bh / ((55 + s['fxSize'] * 1.3) * u))))
            kx = max(1, int(round(bw / (420 * u))))
            nx = 0.5 + 0.5 * np.sin(2 * math.pi * ky * yy / bh)
            ny = 0.5 + 0.5 * np.sin(2 * math.pi * kx * xx / bw)
            amp = (3 + s['fxAmount'] / 100 * 15) * u
            info['flow'] = (28 * u * spd / fps / bw, 60 * u * spd / fps / bh)
        k = min(120, amp) / 0.5
        # beide Karten untereinander in eine Datei (3 gleiche Kanäle)
        both = np.vstack([128 + (nx - 0.5) * k, 128 + (ny - 0.5) * k])
        g = np.clip(both, 0, 255).astype(np.uint8)
        p = wd / ('fliessen-%s.png' % tag)
        cv2.imencode('.png', g)[1].tofile(str(p))
        add(str(p), 'flow')
    elif fx == 'streaks' and s['fxArea'] == 'path':
        T = thick_px(s, H)
        xp, yp = wd / ('fx-xmap-%s.pgm' % tag), wd / ('fx-ymap-%s.pgm' % tag)
        ox, oy, bw, bh, L, T = mark.path_maps(s['fxPath'], s['fxClosed'], True, W, H, T, xp, yp)
        img, speed = strip_layer(s, L, T, H, fps, rng, s['fxClosed'])
        p = wd / ('linien-%s.png' % tag)
        cv2.imencode('.png', img)[1].tofile(str(p))
        add(str(p), 'strip')
        add(str(xp), 'xm')
        add(str(yp), 'ym')
        info['strip'] = {'L': L, 'T': T, 'speed': speed}
        info['area'] = (ox, oy, bw, bh)
    else:
        layers, ops = build_layers(s, bw, bh, H, fps, rng)
        p = wd / ('effekt-%s.png' % tag)
        cv2.imencode('.png', np.vstack(layers))[1].tofile(str(p))
        add(str(p), 'field')
        info['ops'] = ops
    # Maske (Fläche gemalt bzw. Band entlang einer Linie)
    if not (fx == 'streaks' and s['fxArea'] == 'path') and s['fxArea'] != 'full':
        mp = wd / ('fx-maske-%s.png' % tag)
        if s['fxArea'] == 'mask':
            src = masks.get(s['fxMask'])
            if src and Path(src).is_file() and mark:
                mark.mask_crop(src, W, H, ox, oy, bw, bh, mp, s['fxFeather'])
            else:
                mp = None
        else:
            cv2.imencode('.png', path_band_mask(s, W, H, ox, oy, bw, bh))[1].tofile(str(mp))
        if mp:
            add(str(mp), 'mask')
    return files, info


# ---------- FFmpeg-Filtergraph ----------
def esc(e):
    return e.replace(',', '\\,')


def _graph_core(s, W, H, fps, dur, info, chain, cmdfile=None):
    """Kamera + Partikel/Verzerrung (ohne Looks)."""
    parts = []
    if not active(s):
        return parts, chain
    n = [0]
    D = dur + 1

    def lab(p='f'):
        n[0] += 1
        return '[x%s%d]' % (p, n[0])

    def still(src, fmt):
        return '%sformat=%s,loop=loop=-1:size=1,setpts=N/%d/TB,trim=duration=%.3f' % (src, fmt, fps, D)
    inp = info['inputs']
    # ---- Leben im Bild: kleine, weiche Bewegungen auf markierten Stellen ----
    for i, b in enumerate(info.get('lives') or []):
        if 'life%d' % i not in inp:
            continue
        a = b['amount'] / 100.0
        f = 0.12 + b['speed'] / 100.0 * 0.55                        # Hz
        T = 'on/%d' % fps
        k = b['kind']
        x0, y0, x1, y1, x2, y2, x3, y3 = '0', '0', 'W', '0', '0', 'H', 'W', 'H'

        def shift(dx='0', dy='0', z='0'):
            return ('W*(%s)/2+(%s)' % (z, dx), 'H*(%s)/2+(%s)' % (z, dy), 'W-W*(%s)/2+(%s)' % (z, dx), 'H*(%s)/2+(%s)' % (z, dy),
                    'W*(%s)/2+(%s)' % (z, dx), 'H-H*(%s)/2+(%s)' % (z, dy), 'W-W*(%s)/2+(%s)' % (z, dx), 'H-H*(%s)/2+(%s)' % (z, dy))
        if k == 'breathe':
            c = shift(z='%.5f*(1+sin(2*PI*%s*%.4f))' % (0.004 + 0.022 * a, T, f * 0.6))
        elif k == 'look':
            c = shift(dx='W*%.5f*sin(2*PI*%s*%.4f)' % (0.012 + 0.05 * a, T, f * 0.5), dy='H*%.5f*sin(2*PI*%s*%.4f+1.3)' % (0.006 + 0.025 * a, T, f * 0.37))
        elif k == 'float':
            c = shift(dy='H*%.5f*sin(2*PI*%s*%.4f)' % (0.012 + 0.05 * a, T, f * 0.5))
        elif k == 'sway':
            sh = 'W*%.5f*sin(2*PI*%s*%.4f)' % (0.01 + 0.04 * a, T, f * 0.45)
            c = ('(%s)' % sh, '0', 'W+(%s)' % sh, '0', '-(%s)' % sh, 'H', 'W-(%s)' % sh, 'H')
        else:                                                      # blink: kurzer Lidschlag alle paar Sekunden
            per = max(2.2, 7.0 - b['speed'] / 100.0 * 4.0)
            u = 'mod(%s\\,%.3f)' % (T, per)
            q = '(%.3f*if(lt(%s\\,0.24)\\,pow(sin(PI*%s/0.24)\\,2)\\,0))' % (0.25 + 0.4 * a, u, u)
            c = ('0', 'H*%s/2' % q, 'W', 'H*%s/2' % q, '0', 'H-H*%s/2' % q, 'W', 'H-H*%s/2' % q)
        persp = 'perspective=x0=%s:y0=%s:x1=%s:y1=%s:x2=%s:y2=%s:x3=%s:y3=%s:interpolation=linear:eval=frame' % c
        keep, cut, mk, wp, out = lab('o'), lab('c'), lab('m'), lab('w'), lab('l')
        parts.append('%s,split=2%s%s' % (chain, keep, cut))
        parts.append('%scrop=%d:%d:%d:%d,format=yuv420p,%s%s' % (cut, b['w'], b['h'], b['x'], b['y'], persp, wp))
        parts.append('%s%s' % (still(inp['life%d' % i], 'gray'), mk))
        al = lab('a')
        parts.append('%s%salphamerge%s' % (wp, mk, al))
        parts.append('%s%soverlay=%d:%d:shortest=1:format=auto,format=yuv420p%s' % (keep, al, b['x'], b['y'], out))
        chain = '%snull' % out

    # ---- Kamera ----
    P = (40 - s['camSpeed'] * 0.32) * fps          # Dauer einer Bewegung in Videobildern (≈ 8–40 s)
    cam = s['cam']
    grid = s.get('_grid') or (0.5, 0.0)
    if cam != 'none':
        A = s['camAmount'] / 100
        pan0 = 0.05 + A * 0.1                       # feste Randreserve für Schwenks (Bild bleibt gefüllt)
        dx = dy = '0'
        if cam == 'zoom':
            z = '(%.5f*(1-cos(2*PI*on/%.2f))/2)' % (0.02 + A * 0.14, P)
        elif cam == 'zoomout':
            z = '(%.5f*(1+cos(2*PI*on/%.2f))/2)' % (0.02 + A * 0.14, P)
        elif cam == 'pan':
            z = '%.5f' % pan0
            dx = '(W*%s/2*sin(2*PI*on/%.2f))' % (z, P)
        elif cam == 'panv':
            z = '%.5f' % pan0
            dy = '(H*%s/2*sin(2*PI*on/%.2f))' % (z, P)
        elif cam == 'drift':
            z = '%.5f' % pan0
            dx = '(W*%s/2*sin(2*PI*on/%.2f))' % (z, P)
            dy = '(H*%s/2*cos(2*PI*on/%.2f))' % (z, P * 1.3)
        elif cam == 'shake':
            z = '%.5f' % (0.02 + A * 0.04)
            f = 2.4 + s['camSpeed'] / 100 * 3.5          # Wackel-Frequenz in Hz
            dx = '(W*%s/2*(0.6*sin(2*PI*on/%d*%.2f)+0.4*sin(2*PI*on/%d*%.2f+1.3)))' % (z, fps, f, fps, f * 2.17)
            dy = '(H*%s/2*(0.6*sin(2*PI*on/%d*%.2f+2.1)+0.4*sin(2*PI*on/%d*%.2f+0.4)))' % (z, fps, f * 0.83, fps, f * 1.91)
        elif cam == 'beatzoom':
            per, t0 = grid
            z = '(%.5f*exp(-5*mod(on/%d-%.4f+%.1f\\,%.4f)/%.4f))' % (0.012 + A * 0.07, fps, t0, per * 60, per, per)
        elif cam == 'mix':
            zc = 0.04 + A * 0.08
            z = '(%.5f+%.5f*(1-cos(2*PI*on/%.2f))/2)' % (zc, 0.03 + A * 0.06, P * 1.6)
            dx = '(W*%.5f/2*sin(2*PI*on/%.2f))' % (zc, P)
            dy = '(H*%.5f/2*cos(2*PI*on/%.2f))' % (zc, P * 1.3)
        else:                                       # depth
            z = '(0.035+%.5f*(1-cos(2*PI*on/%.2f))/2)' % (0.04 * A, P * 2)
        persp = ('perspective=x0=W*{z}/2+{dx}:y0=H*{z}/2+{dy}:x1=W-W*{z}/2+{dx}:y1=H*{z}/2+{dy}:x2=W*{z}/2+{dx}:y2=H-H*{z}/2+{dy}:'
                 'x3=W-W*{z}/2+{dx}:y3=H-H*{z}/2+{dy}:interpolation=linear:eval=frame').format(z=z, dx=dx, dy=dy)
        cmask = 'cammask' in inp
        if cmask:
            keep, mv = lab('o'), lab('v')
            parts.append('%s,split=2%s%s' % (chain, keep, mv))
            chain = '%snull' % mv
        if cam == 'depth' and 'depth' in inp and not s['camSmooth']:
            A = (0.005 + s['camAmount'] / 100 * 0.022) * W          # größte Verschiebung (nah) in Pixeln
            K = min(A, 120) / 127.0
            ph = '2*PI*T/%.3f' % (P / fps)
            a, b, mx, my, base, out = lab(), lab(), lab('m'), lab('m'), lab(), lab()
            parts.append('%s,split=2%s%s' % (still(inp['depth'], 'gray'), a, b))
            for src, dst, fn, k in ((a, mx, 'sin', K), (b, my, 'cos', K * 0.35)):
                e = "128+(lum(X,Y)-128)*%.5f*%s(%s)" % (k, fn, ph)
                parts.append("%sgeq=lum='%s',scale=%d:%d:flags=bicubic,format=gbrp%s" % (src, esc(e), W, H, dst))
            parts.append('%s,format=gbrp%s' % (chain, base))
            parts.append('%s%s%sdisplace=edge=smear,%s,format=yuv420p%s' % (base, mx, my, persp, out))
            chain = '%snull' % out
        elif cam == 'depth' and 'depth' in inp:
            # Extra weich: Tiefenebenen statt „displace“: displace verschiebt nur in ganzen Pixeln (ruckelt bei langsamer Fahrt),
            # „perspective“ rechnet auf Teilpixel genau -> jede Ebene gleitet sanft, die Ebenen werden nach Tiefe gemischt.
            Amax = min((0.005 + s['camAmount'] / 100 * 0.022) * W, 120.0)      # größte Verschiebung (nah) in Pixeln
            NL = 5
            zb = max(0.035, 2.2 * Amax / W)                                      # Randreserve, damit keine schwarzen Ränder erscheinen
            zz = '(%.5f+%.5f*(1-cos(2*PI*on/%.2f))/2)' % (zb, 0.04 * A, P * 2)

            def warp(c):                                                         # c = Tiefe der Ebene 0..1 (1 = nah)
                amp = Amax * (c * 2 - 1)
                dxx = '(%.3f*sin(2*PI*on/%.2f))' % (amp, P)
                dyy = '(%.3f*cos(2*PI*on/%.2f))' % (amp * 0.35, P)
                return ('perspective=x0=W*{z}/2+{dx}:y0=H*{z}/2+{dy}:x1=W-W*{z}/2+{dx}:y1=H*{z}/2+{dy}:x2=W*{z}/2+{dx}:y2=H-H*{z}/2+{dy}:'
                        'x3=W-W*{z}/2+{dx}:y3=H-H*{z}/2+{dy}:interpolation=linear:eval=frame').format(z=zz, dx=dxx, dy=dyy)
            cp = [lab('c') for _ in range(NL)]
            parts.append('%s,split=%d%s' % (chain, NL, ''.join(cp)))
            dm = [lab('d') for _ in range(NL - 1)]
            parts.append('%s,split=%d%s' % (still(inp['depth'], 'gray'), NL - 1, ''.join(dm)))
            soft = 255.0 / NL * 1.3
            cur = lab('r')
            parts.append('%s%s,format=gbrp%s' % (cp[0], warp(0.5 / NL), cur))
            for i in range(1, NL):
                wp, mk, nx = lab('w'), lab('k'), lab('r')
                parts.append('%s%s,format=gbrp%s' % (cp[i], warp((i + 0.5) / NL), wp))
                t = 255.0 * i / NL
                parts.append("%sscale=%d:%d:flags=bicubic,lut=y='clip((val-%.1f)*%.4f\\,0\\,255)'%s" % (dm[i - 1], W, H, t - soft / 2, 255.0 / soft, mk))
                parts.append('%s%s%smaskedmerge%s' % (cur, wp, mk, nx))
                cur = nx
            parts.append('%sformat=yuv420p[%sx]' % (cur, 'dp'))
            chain = '[dpx]null'
            _ = info.get('depth_size')
        else:
            chain = '%s,%s' % (chain, persp)
        if cmask:                                   # bewegtes Bild nur dort zeigen, wo markiert ist
            k2, v2, mk, out = lab('k'), lab('w'), lab('m'), lab()
            parts.append('%sformat=gbrp%s' % (keep, k2))
            parts.append('%s,format=gbrp%s' % (chain, v2))
            parts.append('%s%s' % (still(inp['cammask'], 'gray'), mk))
            parts.append('%s%s%smaskedmerge,format=yuv420p%s' % (k2, v2, mk, out))
            chain = '%snull' % out
    fx = s['fx']
    if fx == 'none':
        return parts, chain
    ox, oy, bw, bh = info['area']
    full = (ox, oy, bw, bh) == (0, 0, W, H)
    # ---- Fließen / Hitzeflimmern / Wellen ----
    if fx in FLOW_FX:
        hs, vs = info['flow']
        f, fa, fb, mx, my = lab(), lab(), lab(), lab('m'), lab('m')
        parts.append('%s,split=2%s%s' % (still(inp['flow'], 'gray'), fa, fb))
        parts.append('%scrop=%d:%d:0:0,scroll=horizontal=%.6f:vertical=%.6f,format=gbrp%s' % (fa, bw, bh, hs, vs * 0.4, mx))
        parts.append('%scrop=%d:%d:0:%d,scroll=horizontal=%.6f:vertical=%.6f,format=gbrp%s' % (fb, bw, bh, bh, -hs * 0.5, vs, my))
        base, out = lab(), lab()
        if full and 'mask' not in inp:
            parts.append('%s,format=gbrp%s' % (chain, base))
            parts.append('%s%s%sdisplace=edge=smear,format=yuv420p%s' % (base, mx, my, out))
        else:
            keep, cut, disp, mk, dm = lab(), lab(), lab(), lab('k'), lab()
            parts.append('%s,split=2%s%s' % (chain, keep, cut))
            parts.append('%scrop=%d:%d:%d:%d,format=gbrp%s' % (cut, bw, bh, ox, oy, base))
            parts.append('%s%s%sdisplace=edge=smear%s' % (base, mx, my, disp))
            if 'mask' in inp:
                parts.append('%s,scale=%d:%d%s' % (still(inp['mask'], 'gray'), bw, bh, mk))
                parts.append('%s%salphamerge%s' % (disp, mk, dm))
                disp = dm
            parts.append('%s%soverlay=%d:%d:shortest=0:eof_action=pass,format=yuv420p%s' % (keep, disp, ox, oy, out))
        return parts, '%snull' % out
    # ---- Leucht-/Partikel-Ebene (Graustufen) ----
    G = lab('g')
    if 'strip' in inp:
        st = info['strip']
        raw, xm, ym = lab(), lab('m'), lab('m')
        parts.append('%s,scroll=horizontal=%.6f%s' % (still(inp['strip'], 'gray'), st['speed'], raw))
        for src, dst in ((inp['xm'], xm), (inp['ym'], ym)):
            parts.append('%sloop=loop=-1:size=1,setpts=N/%d/TB,trim=duration=%.3f,format=gray16%s' % (src, fps, D, dst))
        parts.append('%s%s%sremap=fill=black,format=gray%s' % (raw, xm, ym, G))
    else:
        ops = info['ops']
        K = max(2, min(4, int(round(math.sqrt(16e6 / max(bw * bh, 1))))))      # Oversampling für ruckelfreie Bewegung
        ls = [lab() for _ in ops]
        parts.append('%s,split=%d%s' % (still(inp['field'], 'gray'), len(ops), ''.join(ls)) if len(ops) > 1 else
                     '%s%s' % (still(inp['field'], 'gray'), ls[0]))
        cur = None
        for i, (op, hs, vs) in enumerate(ops):
            m = lab()
            if hs or vs:      # scroll bewegt nur in ganzen Pixeln -> größer rechnen, dann zurückskalieren (sanfte Bewegung)
                sc = (',scale=%d:%d:flags=bilinear,scroll=horizontal=%.6f:vertical=%.6f,scale=%d:%d:flags=area' % (bw * K, bh * K, hs, vs, bw, bh)
                      if K > 1 else ',scroll=horizontal=%.6f:vertical=%.6f' % (hs, vs))
            else:
                sc = ''
            parts.append('%scrop=%d:%d:0:%d%s%s' % (ls[i], bw, bh, i * bh, sc, m))
            if cur is None:
                cur = m
            else:
                nx = lab()
                parts.append('%s%sblend=all_mode=%s:shortest=1%s' % (cur, m, op, nx))
                cur = nx
        parts.append('%snull%s' % (cur, G))
    al = lab('a')
    beat = bool(cmdfile and s['fxBeat'])
    gain = {'sparks': 1.45, 'glitter': 1.4, 'dust': 1.25}.get(fx, 1.0) * (255 / 235 if beat else 1)
    parts.append("%slut=c0='min(255\\,val*%.3f)'%s" % (G, s['fxAlpha'] / 100 * gain, al))
    if beat:                                       # im Takt: Sichtbarkeit folgt der Lautstärke
        md, a2 = lab('k'), lab('a')
        parts.append('color@fxb=c=0xffffff:s=%dx%d:r=%d:d=%.3f,sendcmd=f=%s,format=gray%s' % (bw, bh, fps, D, cmdfile, md))
        parts.append('%s%sblend=all_mode=multiply:shortest=1%s' % (al, md, a2))
        al = a2
    if 'mask' in inp:
        mk, a2 = lab('k'), lab('a')
        parts.append('%s,scale=%d:%d%s' % (still(inp['mask'], 'gray'), bw, bh, mk))
        parts.append('%s%sblend=all_mode=multiply:shortest=1%s' % (al, mk, a2))
        al = a2
    cols = info['colors'][:8] or ['#ffffff', '#ffffff']
    if len(cols) < 2:
        cols = cols * 2
    cs = ':'.join('c%d=0x%s' % (i, c[1:]) for i, c in enumerate(cols))
    col, lay, out = lab('c'), lab('l'), lab()
    parts.append('gradients=s=%dx%d:%s:nb_colors=%d:x0=0:y0=0:x1=%d:y1=%d:r=%d:d=1:speed=0.00001,trim=end_frame=1,'
                 'loop=loop=-1:size=1,setpts=N/%d/TB,trim=duration=%.3f,format=yuv420p%s' % (
                     bw, bh, cs, len(cols), bw, bh, fps, fps, D, col))
    parts.append('%s%salphamerge,format=yuva420p%s' % (col, al, lay))
    base = lab('b')
    parts.append('%s%s' % (chain, base))
    parts.append('%s%soverlay=%d:%d:shortest=0:eof_action=pass,format=yuv420p%s' % (base, lay, ox, oy, out))
    return parts, '%snull' % out


def glitch_commands(grid, dur, W, strength):
    """sendcmd-Datei für den Glitch: Farbkanäle verrutschen kurz auf jeden Schlag."""
    per, t0 = grid
    k = max(2, int(W / 1920 * (4 + strength * 0.2)))
    out, t = [], t0 % per
    rng = random.Random(7)
    while t < dur:
        d = rng.choice((-1, 1)) * k
        out.append('%.3f rgbashift@gl rh %d, rgbashift@gl bh %d, rgbashift@gl gv %d;\n' % (t, d, -d, rng.choice((-1, 1)) * k // 2))
        out.append('%.3f rgbashift@gl rh %d, rgbashift@gl bh 0, rgbashift@gl gv 0;\n' % (t + min(0.12, per * 0.3), 0))
        t += per
    return ''.join(out)


def graph(s, W, H, fps, dur, info, chain, cmdfile=None):
    """Hängt Kamera + Effekt + Look an die Bild-Kette an. Rückgabe (Teile, neue Kette)."""
    parts, chain = _graph_core(s, W, H, fps, dur, info, chain, cmdfile)
    look = s.get('look', 'none')
    if look == 'none':
        return parts, chain
    A = s['lookAmount'] / 100.0
    T = 14 - s['lookSpeed'] * 0.12                      # Sekunden für einen langsamen Durchlauf
    per, t0 = s.get('_grid') or (0.5, 0.0)
    ph = 'mod(t-%.4f+%.1f,%.4f)/%.4f' % (t0, per * 60, per, per)
    if look == 'pulse':
        f = "eq=brightness='%.3f*exp(-6*%s)':saturation='1+%.3f*exp(-6*%s)':eval=frame" % (0.02 + A * 0.12, ph, 0.1 + A * 0.7, ph)
    elif look == 'flash':
        f = "eq=brightness='%.3f*exp(-10*%s)':contrast='1+%.3f*exp(-10*%s)':eval=frame" % (0.06 + A * 0.3, ph, A * 0.3, ph)
    elif look == 'glitch':
        gf = s.get('_glfile')
        if not gf:
            return parts, chain
        f = "rgbashift@gl=rh=0:bh=0:gv=0,sendcmd=f=%s,rgbashift@gl=rh=0:bh=0:gv=0" % gf
        f = "sendcmd=f=%s,rgbashift@gl=rh=0:bh=0:gv=0" % gf
    elif look == 'vignette':
        f = "vignette=angle='PI/%.2f+%.3f*sin(2*PI*t/%.2f)':eval=frame" % (7 - A * 3, 0.15 + A * 0.25, T / 3)
    elif look == 'grain':
        f = 'noise=alls=%d:allf=t+u' % int(6 + A * 34)
    elif look == 'vhs':
        k = max(2, int(W / 1920 * (2 + A * 5)))
        f = 'rgbashift=rh=%d:bh=%d,noise=alls=%d:allf=t,eq=saturation=%.2f:contrast=1.08' % (-k, k, int(8 + A * 22), 1.15 + A * 0.4)
    elif look == 'hue':
        f = "hue=h='%.1f*sin(2*PI*t/%.2f)':s=1.1" % (30 + A * 150, T)
    elif look == 'leaks':
        base, g, out = '[xlb]', '[xlg]', '[xlo]'
        parts.append('%s,format=yuv420p%s' % (chain, base))
        parts.append('gradients=s=160x90:c0=0xff7a2e:c1=0x000000:c2=0xff2e88:c3=0x000000:nb_colors=4:type=radial:r=25:d=%.3f:speed=%.3f,'
                     'scale=%d:%d:flags=bilinear,format=yuv420p%s' % (dur + 1, 0.03 + s['lookSpeed'] / 100 * 0.1, W, H, g))
        parts.append('%s%sblend=all_mode=screen:all_opacity=%.2f%s' % (base, g, 0.2 + A * 0.5, out))
        return parts, '%snull' % out
    else:
        return parts, chain
    return parts, '%s,%s' % (chain, f)


def beat_commands(levels, step=0.1):
    """Im Takt: Sichtbarkeit der Effekte folgt der Lautstärke (sendcmd ändert die Graustufe von color@fxb)."""
    out = []
    for k, lv in enumerate(levels):
        v = int(round((0.5 + 0.5 * lv) * 255))
        out.append('%.2f color@fxb c 0x%02x%02x%02x;\n' % (k * step, v, v, v))
    return ''.join(out)
