#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""
gen_drum_kit.py: GR!MM DRUM's percussion kit described in plain units (Hz, seconds, frequency
ratios), written as integer tables for the FM-1's chip (no floating point there):
firmware/gen/drum_kit.h. Run: python3 tools/gen_drum_kit.py firmware/gen/drum_kit.h

An instrument: up to 10 partials (sines) + a filtered noise + a "metal" (6 inharmonic squares,
as a TR-808's) + repeated strikes (jingles shaken, chains):
  f0      base frequency (Hz); 0: the key's pitch (the melodic kits)
  parts   [(ratio, amplitude 0..1, T60 s, bloom 0..1)]: the bloom delays a partial's rise
          (a gong's upper partials opening after the strike)
  bloom   the bloom's time (s)
  pitch   (start ratio, glide time s): a skin tightened by the strike
  noise   (level, filter LP/HP/BP, cutoff Hz, resonance 0..127, T60 s, attack s)
  metal   the metal's level (through the noise's filter)
  hits    [(ms, gain)] further strikes; jitter: each strike detunes the partials anew (chains)
  click   (level, filter, cutoff Hz, resonance, T60 s): the mallet's short noise
  gain    output gain
"""
import math
import os
import sys

OUT = sys.argv[1] if len(sys.argv) > 1 else "drum_kit.h"

FS, CTL = 44100, 32
T60_MIN, T60_MAX = 0.005, 30.0

# The chip's tables: the decay a 32-frame block for a T60 of 5 ms (0) .. 30 s (127), logarithmic;
# 2^(s / 12) for s = -24 .. +24
T60K = [min((1 << 24) - 1, int(round(10 ** (-3 * CTL / ((T60_MIN * (T60_MAX / T60_MIN) ** (i / 127)) * FS)) * (1 << 24))))
        for i in range(128)]
SEMI = [int(round(2 ** (s / 12) * 65536)) for s in range(-24, 25)]


def t60i(sec):
    return max(0, min(127, round(127 * math.log(max(sec, T60_MIN) / T60_MIN) / math.log(T60_MAX / T60_MIN))))


CUTOFF_HZ = [30, 32, 33, 35, 37, 38, 40, 42, 45, 47, 49, 52, 54, 57, 60, 63, 66, 70, 73, 77, 81, 85, 89, 94,
             98, 103, 108, 114, 120, 126, 132, 139, 146, 153, 161, 169, 178, 187, 196, 206, 217, 228, 239, 251,
             264, 278, 292, 306, 322, 338, 355, 373, 392, 412, 433, 455, 478, 502, 528, 555, 583, 612, 643, 676,
             710, 746, 784, 824, 865, 909, 955, 1004, 1055, 1108, 1164, 1223, 1285, 1351, 1419, 1491, 1566, 1646,
             1729, 1817, 1909, 2006, 2107, 2214, 2326, 2444, 2568, 2698, 2835, 2979, 3130, 3289, 3455, 3630, 3814,
             4008, 4211, 4424, 4648, 4884, 5132, 5392, 5665, 5952, 6254, 6571, 6904, 7254, 7621, 8008, 8414,
             8840, 9288, 9759, 10253, 10773, 11319, 11893, 12496, 13129, 13794, 14494, 15228, 16000]


def cut(hz):
    """Hz -> GR!MM's filter cutoff (index 0..127 << 8, interpolated)."""
    hz = max(30, min(16000, hz))
    for i in range(127):
        a, b = CUTOFF_HZ[i], CUTOFF_HZ[i + 1]
        if a <= hz <= b:
            return int(round((i + math.log(hz / a) / math.log(b / a)) * 256))
    return 127 << 8


LP, HP, BP = 0, 1, 2
MEMB = [1.0, 1.59, 2.14, 2.30, 2.65]                          # modes d'une membrane circulaire
TIMP = [1.0, 1.504, 1.742, 2.0, 2.245, 2.494]                 # a tuned timpani (its modes)
BELL = [0.5, 1.0, 1.2, 1.5, 2.0, 2.66, 3.0, 4.0, 5.33]        # a church bell: hum, prime, tierce...
GONG = [1.0, 1.52, 2.03, 2.61, 3.12, 3.86, 4.47, 5.25, 6.02, 7.1]

D = {}  # instruments
D["guerre"] = dict(name="War Drum", f0=50, parts=[(1, 1, 1.8, 0), (1.59, .35, .6, 0), (2.14, .18, .35, 0), (2.65, .08, .2, 0)],
                   pitch=(1.7, .11), noise=(.38, BP, 170, 25, .3, 0), gain=1.0)
D["caisse"] = dict(name="Kick Drum", f0=60, parts=[(1, 1, .9, 0), (1.59, .3, .35, 0), (2.14, .14, .2, 0)],
                   pitch=(2.0, .055), noise=(.32, BP, 320, 20, .14, 0), gain=1.0)
D["baton"] = dict(name="Rim Stick", f0=880, parts=[(1, 1, .05, 0), (2.31, .5, .035, 0), (3.72, .3, .02, 0)],
                  noise=(.55, BP, 2600, 60, .03, 0), gain=.6)
D["claire"] = dict(name="March Snare", f0=185, parts=[(1, 1, .16, 0), (1.74, .45, .11, 0)],
                   pitch=(1.25, .02), noise=(1.0, HP, 1700, 0, .3, 0), gain=.75)
D["chaines"] = dict(name="Chains", f0=5600, parts=[(1, .55, .18, 0), (1.31, .5, .15, 0), (1.74, .45, .13, 0), (2.18, .35, .11, 0), (2.83, .3, .09, 0)],
                    noise=(.55, BP, 7500, 60, .04, 0), metal=.35, click=(.45, HP, 9000, 0, .01),
                    hits=[(0, 1), (35, .8), (62, .9), (110, .6), (140, .75), (190, .5), (232, .65), (300, .45), (342, .4), (420, .35),
                          (470, .3), (560, .25), (640, .2), (760, .14)],
                    jitter=1, gain=.42)
D["cadre"] = dict(name="Bodhran", f0=96, parts=[(1, 1, .38, 0), (1.59, .4, .2, 0), (2.14, .2, .12, 0)],
                  pitch=(1.15, .03), noise=(.45, BP, 520, 22, .08, 0), gain=1.0)
D["tom"] = dict(name="Tom", f0=82, parts=[(1, 1, .85, 0), (1.59, .35, .35, 0), (2.14, .15, .2, 0)],
                pitch=(1.3, .05), noise=(.28, BP, 420, 18, .1, 0), gain=1.0)
D["grelots"] = dict(name="Jingles", f0=5200, parts=[(1, .35, .09, 0), (1.33, .3, .08, 0), (1.71, .25, .07, 0)],
                    noise=(.45, HP, 7000, 0, .07, 0), metal=.25, hits=[(0, 1), (14, .55)], gain=.45)
D["grelots_doux"] = dict(D["grelots"], name="Soft Jingles", noise=(.3, HP, 6500, 0, .05, 0), hits=[(0, .7)], gain=.35)
D["tambourin_secoue"] = dict(name="Tamb Shake", f0=4800, parts=[(1, .3, .12, 0), (1.21, .3, .1, 0), (1.47, .25, .09, 0), (1.79, .2, .08, 0)],
                             noise=(.4, HP, 6000, 0, .12, 0), metal=.2,
                             hits=[(0, 1), (45, .7), (95, .9), (145, .6), (205, .75), (265, .45), (335, .35), (410, .2)], gain=.42)
D["gong"] = dict(name="Gong", f0=82, parts=[(r, a, t, b) for r, a, t, b in zip(GONG, [1, .8, .7, .6, .55, .5, .45, .4, .35, .3],
                                                                            [9, 7, 6, 5, 4.5, 4, 3.5, 3, 2.5, 2],
                                                                            [0, .2, .4, .6, .7, .8, .85, .9, .9, .9])],
                 bloom=1.2, noise=(.16, LP, 3200, 10, 2.2, .35), metal=.08, shimmer=.003, gain=.5)
D["tamtam"] = dict(D["gong"], name="Tam-Tam", f0=55, bloom=2.0,
                   parts=[(r, a, t * 1.5, min(1, b * 1.1)) for r, a, t, b in D["gong"]["parts"]],
                   noise=(.2, LP, 2400, 10, 3.5, .6), shimmer=.004, vel_linear=1, vel_bright=0, gain=.55)
D["cloche"] = dict(name="Knell", f0=220, parts=[(r, a, t, 0) for r, a, t in zip(BELL, [.55, 1, .7, .4, .8, .3, .3, .22, .15],
                                                                                         [14, 9, 7, 5, 6, 3, 2.6, 2, 1.4])],
                   noise=(.22, BP, 3000, 30, .03, 0), shimmer=.0008, gain=.45)
D["cloche_grave"] = dict(D["cloche"], name="Low Knell", f0=147, gain=.5)
D["clochette"] = dict(name="Handbell", f0=1320, parts=[(1, 1, 1.6, 0), (1.2, .5, 1.2, 0), (1.5, .35, 1.0, 0), (2.0, .5, .8, 0), (2.66, .2, .5, 0)],
                      noise=(.15, HP, 5000, 0, .01, 0), gain=.35)
D["cymbale"] = dict(name="Cymbal", f0=430, parts=[(r, a, t, 0) for r, a, t in zip([1, 1.83, 2.69, 3.47, 4.6, 5.9, 7.3],
                                                                                         [.25, .22, .2, .18, .15, .12, .1],
                                                                                         [1.1, 1.0, .9, .8, .7, .6, .5])],
                   noise=(.7, HP, 3500, 15, 1.5, 0), metal=.2, shimmer=.002, click=(.7, BP, 4500, 10, .04), gain=.55)
D["enclume"] = dict(name="Anvil", f0=1050, parts=[(1, 1, 1.3, 0), (2.43, .7, .9, 0), (3.95, .5, .6, 0), (5.66, .4, .45, 0), (7.4, .3, .3, 0)],
                    noise=(.5, BP, 4000, 30, .02, 0), shimmer=.001, gain=.45)
D["tambourin"] = dict(name="Tambourine", f0=4800, parts=[(1, .5, .25, 0), (1.21, .45, .22, 0), (1.47, .4, .2, 0), (1.79, .3, .18, 0)],
                      noise=(.55, HP, 5500, 0, .18, 0), metal=.2, hits=[(0, 1), (9, .5)], gain=.45)
D["cymbales_doigts"] = dict(name="Zills", f0=2800, parts=[(1, 1, 3.2, 0), (2.76, .5, 2.0, 0), (5.4, .3, 1.2, 0)],
                            noise=(.1, HP, 8000, 0, .01, 0), gain=.32)
D["claves"] = dict(name="Claves", f0=2500, parts=[(1, 1, .07, 0), (2.7, .2, .03, 0)], noise=(.2, BP, 2500, 40, .01, 0), gain=.55)
D["bloc"] = dict(name="Woodblock", f0=1050, parts=[(1, 1, .09, 0), (2.25, .4, .05, 0), (3.6, .2, .03, 0)],
                 noise=(.3, BP, 1600, 30, .015, 0), gain=.6)
# The levels balanced (peaks measured by host_test at velocity 120)
LEVEL_FIX = {'guerre': 0.573, 'caisse': 0.574, 'baton': 0.489, 'claire': 0.342, 'chaines': 0.697, 'cadre': 0.5, 'tom': 0.504, 'grelots': 0.842, 'grelots_doux': 1.176, 'tambourin_secoue': 0.875, 'gong': 0.566, 'tamtam': 0.565, 'cloche': 0.521, 'cloche_grave': 0.529, 'clochette': 0.565, 'cymbale': 0.599, 'enclume': 0.429, 'tambourin': 0.58, 'cymbales_doigts': 0.612, 'claves': 0.656, 'bloc': 0.511}
for _k, _f in LEVEL_FIX.items():
    D[_k]['gain'] = D[_k].get('gain', 1) * _f

# The melodic kits (f0 = 0: the key's pitch)
D["timbale"] = dict(name="Timpani", f0=0, parts=[(r, a, t, 0) for r, a, t in zip(TIMP, [1, .6, .4, .35, .25, .2], [3.5, 2.5, 2, 1.8, 1.5, 1.2])],
                    pitch=(1.025, .3), noise=(.25, LP, 900, 10, .05, 0), gain=.9)
D["gong_m"] = dict(D["gong"], name="Gong", f0=0)
D["cloche_m"] = dict(D["cloche"], name="Bell", f0=0)

# The DUNGEON kit's General MIDI map: key -> (instrument, its own f0 or 0)
KEYMAP = {35: ("guerre", 0), 36: ("caisse", 0), 37: ("baton", 0), 38: ("claire", 0), 39: ("chaines", 0), 40: ("cadre", 0),
          41: ("tom", 73), 42: ("grelots", 0), 43: ("tom", 87), 44: ("grelots_doux", 0), 45: ("tom", 104), 46: ("tambourin_secoue", 0),
          47: ("tom", 123), 48: ("tom", 147), 49: ("gong", 0), 50: ("tom", 175), 51: ("cloche", 0), 52: ("cymbale", 0),
          53: ("enclume", 0), 54: ("tambourin", 0), 55: ("cymbales_doigts", 0), 56: ("clochette", 0), 57: ("tamtam", 0),
          58: ("chaines", 0), 59: ("cloche_grave", 0), 60: ("bloc", 1250), 61: ("bloc", 980), 62: ("cadre", 128), 63: ("cadre", 150),
          64: ("cadre", 110), 65: ("tom", 196), 66: ("tom", 220), 67: ("clochette", 1570), 68: ("clochette", 1175),
          69: ("grelots_doux", 0), 70: ("grelots", 0), 71: ("cymbales_doigts", 3300), 72: ("cymbales_doigts", 2400),
          73: ("chaines", 0), 74: ("chaines", 0), 75: ("claves", 0), 76: ("bloc", 1050), 77: ("bloc", 800), 78: ("baton", 0),
          79: ("baton", 0), 80: ("clochette", 2100), 81: ("clochette", 1760)}

KEY_NAME = {35: "WAR DRUM", 36: "KICK", 37: "RIM STICK", 38: "MARCH SNARE", 39: "CHAINS", 40: "BODHRAN", 41: "DEEP TOM",
            42: "JINGLES", 43: "FLOOR TOM", 44: "SOFT JINGLE", 45: "LOW TOM", 46: "TAMB SHAKE", 47: "MID TOM", 48: "HIGH TOM",
            49: "GONG", 50: "TOP TOM", 51: "KNELL", 52: "CYMBAL", 53: "ANVIL", 54: "TAMBOURINE", 55: "ZILLS", 56: "HANDBELL",
            57: "TAM-TAM", 58: "SHACKLES", 59: "LOW KNELL", 60: "HIGH BLOCK", 61: "TEMPLE BLOCK", 62: "HIGH FRAME",
            63: "TOP FRAME", 64: "LOW FRAME", 65: "SKY TOM", 66: "SPIRE TOM", 67: "HIGH BELL", 68: "CHAPEL BELL",
            69: "DIM JINGLE", 70: "SPUR JINGLE", 71: "HIGH ZILLS", 72: "LOW ZILLS", 73: "CHAIN DROP", 74: "GRAVE CHAIN",
            75: "CLAVES", 76: "WOODBLOCK", 77: "LOW BLOCK", 78: "BONE CLICK", 79: "SKULL TAP", 80: "ALTAR BELL",
            81: "VESPER BELL"}
assert set(KEY_NAME) == set(KEYMAP) and len(set(KEY_NAME.values())) == len(KEY_NAME)
assert max(len(v) for v in KEY_NAME.values()) <= 12
KITS = ["DUNGEON", "TIMPANI", "GONGS", "BELLS"]
MELODIC = {1: "timbale", 2: "gong_m", 3: "cloche_m"}

NP, NH = 10, 16
names = list(D)
idx = {n: i for i, n in enumerate(names)}


def q(v, s):
    return int(round(v * s))


lines = ["/* drum_kit.h: written by tools/gen_drum_kit.py (not by hand: change the script) */",
         "/* DK_T60K[i]: the decay a 32-frame block, Q24, for a T60 of 5 ms (0) .. 30 s (127) */",
         "static const int32_t DK_T60K[128] = {" + ", ".join(map(str, T60K)) + "};",
         "/* DK_SEMI_Q16[s + 24]: 2^(s / 12), Q16, s = -24 .. +24 */",
         "static const int32_t DK_SEMI_Q16[49] = {" + ", ".join(map(str, SEMI)) + "};",
         f"#define DK_NDEF {len(names)}", f"#define DK_NP {NP}", f"#define DK_NH {NH}",
         "enum { DKF_LP, DKF_HP, DKF_BP };",
         "typedef struct {",
         "    uint32_t f0_q4;                 /* Hz x 16; 0: the key's pitch */",
         "    uint8_t np, nh, jitter, fixed;  /* partials, strikes, jitter, a fixed pitch (TUNE ignored) */",
         "    uint16_t ratio_q12[DK_NP];      /* the ratio to f0, Q12 */",
         "    int16_t amp_q15[DK_NP];",
         "    uint8_t t60[DK_NP];             /* DK_T60K's index */",
         "    uint8_t bloom[DK_NP];           /* bloom 0..255 */",
         "    uint8_t bloom_t60;",
         "    uint16_t pstart_q12; uint8_t pglide;   /* the pitch glide: its start (Q12, 4096: none), time */",
         "    int16_t nlev; uint8_t ntype, nres, nt60; uint16_t ncut, natk;   /* the noise: level Q15, filter, attack (blocks) */",
         "    int16_t mlev;                   /* the metal, Q15 */",
         "    uint8_t hits;                   /* its strikes: DK_HIT_BLK[hits], DK_HIT_GAIN[hits] (0: one strike) */",
         "    int16_t gain_q12;",
         "    uint16_t shimmer_q15;           /* shimmer: the partials' pitch wavering, Q15 (0.003 = 98) */",
         "    int16_t clev; uint8_t ctype, cres, ct60; uint16_t ccut;   /* the attack (mallet): a short filtered noise */",
         "    uint8_t vel_linear, vel_bright; /* velocity: 1 linear force (else squared); 1: the upper partials follow it */",
         "} dk_def_t;",
         "static const dk_def_t DK_DEF[DK_NDEF] = {"]
HITS = [([0] * NH, [255] + [0] * (NH - 1))]     # (row 0: one strike, the most instruments')
for n in names:
    d = D[n]
    parts = d.get("parts", [])
    assert len(parts) <= NP
    pad = lambda arr, v=0: (arr + [v] * NP)[:NP]
    ratio = pad([q(p[0], 4096) for p in parts])
    amp = pad([q(p[1], 32767) for p in parts])
    t60 = pad([t60i(p[2]) for p in parts])
    bl = pad([q(p[3] if len(p) > 3 else 0, 255) for p in parts])
    ps, pg = d.get("pitch", (1.0, .01))
    nl, nt, nc, nr, nt60, na = d.get("noise", (0, LP, 1000, 0, .01, 0))
    hits = d.get("hits", [(0, 1)])
    cl = d.get("click", (0, BP, 1000, 0, .01))
    hb = ([q(h[0] / 1000 * FS / CTL, 1) for h in hits] + [0] * NH)[:NH]
    hg = ([q(h[1], 255) for h in hits] + [0] * NH)[:NH]
    if (hb, hg) not in HITS:
        HITS.append((hb, hg))
    lines.append(f"    /* {d['name']} */")
    lines.append(f"    {{{q(d['f0'], 16)}, {len(parts)}, {len(hits)}, {d.get('jitter', 0)}, {1 if d.get('fixed') else 0}, "
                 f"{{{', '.join(map(str, ratio))}}}, {{{', '.join(map(str, amp))}}}, {{{', '.join(map(str, t60))}}}, "
                 f"{{{', '.join(map(str, bl))}}}, {t60i(d.get('bloom', .5))}, {q(ps, 4096)}, {t60i(pg)}, "
                 f"{q(nl, 32767)}, {nt}, {nr}, {t60i(nt60)}, {cut(nc)}, {max(0, q(na * FS / CTL, 1))}, "
                 f"{q(d.get('metal', 0), 32767)}, {HITS.index((hb, hg))}, {q(d.get('gain', 1), 4096)}, {q(d.get('shimmer', 0), 32768)}, "
                 f"{q(cl[0], 32767)}, {cl[1]}, {cl[3]}, {t60i(cl[4])}, {cut(cl[2])}, "
                 f"{d.get('vel_linear', 0)}, {d.get('vel_bright', 1)}}},")
lines.append("};")
lines.append(f"#define DK_NHITS {len(HITS)}")
lines.append("/* the strikes (repeated: jingles shaken, chains): blocks from the first, force 0..255 */")
lines.append("static const uint16_t DK_HIT_BLK[DK_NHITS][DK_NH] = {" + ", ".join("{" + ", ".join(map(str, b)) + "}" for b, _ in HITS) + "};")
lines.append("static const uint8_t DK_HIT_GAIN[DK_NHITS][DK_NH] = {" + ", ".join("{" + ", ".join(map(str, g)) + "}" for _, g in HITS) + "};")
LO, HI = min(KEYMAP), max(KEYMAP)
assert set(range(LO, HI + 1)) == set(KEYMAP)    # (every key LO .. HI an instrument: the others fold by octaves)
km = []
for k in range(LO, HI + 1):
    inst, f0 = KEYMAP[k]
    assert q(f0, 16) < 65536
    km.append((idx[inst], q(f0, 16), KEY_NAME[k]))
lines.append(f"/* DUNGEON: key DK_KEY_LO + i -> instrument, its own f0 (Hz x 16; 0: the instrument's); the keys under DK_KEY_LO\n"
             f" * and over DK_KEY_HI fold by octaves (drums.c dk_key) */")
lines.append(f"#define DK_KEY_LO {LO}")
lines.append(f"#define DK_KEY_HI {HI}")
lines.append(f"static const uint8_t DK_KEY_DEF[{HI - LO + 1}] = {{" + ", ".join(str(a) for a, _, _ in km) + "};")
lines.append(f"static const uint16_t DK_KEY_F0[{HI - LO + 1}] = {{" + ", ".join(str(b) for _, b, _ in km) + "};")
lines.append("/* DUNGEON: each key's name (the header shows it as it sounds) */")
names_u = sorted(set(n for _, _, n in km))
lines.append(f"#define DK_NNAME {len(names_u)}")
lines.append("static const char *const DK_NAME[DK_NNAME] = {" + ", ".join(f'"{n}"' for n in names_u) + "};")
lines.append(f"static const uint8_t DK_KEY_NAME[{HI - LO + 1}] = {{" + ", ".join(str(names_u.index(n)) for _, _, n in km) + "};")
lines.append(f"#define DK_NKIT {len(KITS)}")
lines.append("static const char *const DK_KIT_NAME[DK_NKIT] = {" + ", ".join(f'"{k}"' for k in KITS) + "};")
lines.append("static const uint8_t DK_KIT_DEF[DK_NKIT] = {0, " + ", ".join(str(idx[MELODIC[i]]) for i in range(1, len(KITS))) + "};")
lines.append("#ifdef DK_STANDALONE                 /* the instruments' names (the test bench only) */")
lines.append("static const char *const DK_DEF_NAME[DK_NDEF] = {" + ", ".join(f'"{D[n]["name"]}"' for n in names) + "};")
lines.append("#endif")
open(OUT, "w", encoding="utf-8").write("\n".join(lines) + "\n")
print(f"{len(names)} instruments, {len(KEYMAP)} DUNGEON keys")
