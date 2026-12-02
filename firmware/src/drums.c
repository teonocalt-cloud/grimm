/* SPDX-License-Identifier: GPL-3.0-only
 * GR!MM DRUM: Copyright (C) 2026 GR!MM contributors */
/* GR!MM's DRUM source: a percussion kit for dungeon synth.
 *   KIT     DUNGEON: a key, an instrument (the General MIDI drum map: 35 WAR DRUM, 36 KICK, 38 MARCH SNARE, 39 CHAINS,
 *           41 .. 50 six toms, 49 GONG, 51 KNELL, 52 CYMBAL, 53 ANVIL, 57 TAM-TAM, 75 .. 77 woods; firmware/gen/drum_kit.h);
 *           TIMPANI, GONGS, BELLS: the key is the pitch
 *   TUNE    -24 .. +24 semitones (24: as made)
 *   DECAY   shorter .. longer (64: as made)
 *   COLOR   darker .. brighter (64: as made)
 * An instrument: up to DK_NP partials (sines, each its own decay and "bloom", the late opening of a gong's upper
 * partials, and "shimmer", a slow wavering of their pitch), a pitch glide (a struck skin), a filtered noise (Felucca's
 * trapezoidal SVF, dsp.c), a "metal" (six inharmonic squares, as a TR-808's), a short "attack" noise (a mallet's) and
 * repeated strikes (jingles shaken, chains). The instruments are described in plain units (Hz, seconds) in
 * tools/gen_drum_kit.py, which writes firmware/gen/drum_kit.h.
 * A DRUM note is a strike: it rings out by itself, a key released does not stop it (voices.c env_tick); the same key
 * again strikes the sound still ringing (a roll on a tam-tam builds up). With VELOCITY ON (SYSTEM 3) the velocity sets
 * the strike's force and brightness; the engine takes it itself (not the track's volume curve).
 * The chip's rules (docs/RULES.md): integers only (Q15, Q24, 32-bit phases), no 64-bit division, the envelopes once a
 * control block (CTL frames), interpolated within it.
 * State: dk_slot[voice] (~0.5 KB each, RAM); voice_t is unused. */

#include "drum_kit.h"

#define DK_CTL 32                               /* (voices.c CTL) */
#define DK_NM 6                                 /* the metal's squares */
#define DK_SILENT (1 << 12)                     /* Q24: below it a part is silent (-72 dB) */
static const uint32_t DK_METAL_INC[DK_NM] = {   /* 205.3, 304.4, 369.6, 522.7, 540, 800 Hz (a TR-808's) */
    19995013u, 29646390u, 35996000u, 50906904u, 52591445u, 77913239u};

typedef struct {
    const dk_def_t *d;
    uint32_t ph[DK_NP], inc0[DK_NP], inc[DK_NP];   /* phases, base increments, this block's */
    int32_t amp[DK_NP], k[DK_NP];               /* Q24: amplitude, decay a block */
    int32_t jf[DK_NP];                          /* chains: each partial's detune for this strike, Q12 */
    uint32_t sph[DK_NP];                        /* shimmer: a slow wave a partial */
    int32_t bloom, kbloom;                      /* Q24: 1 -> 0, the part of the blooming partials still closed */
    int32_t glide, kglide, pstart;              /* the pitch glide: Q24 1 -> 0; its start, Q12 */
    int32_t nenv, nk, natk, natk_left, npeak;   /* the noise: Q24 */
    uint32_t mph[DK_NM];
    tsvf_t f; int32_t fk, ic1, ic2;
    tsvf_t cf; int32_t cfk, cic1, cic2, cenv, ck;   /* the attack (mallet): a short filtered noise, Q24 */
    uint32_t rng;
    int32_t blk, hit, next_hit, vel_q15, vlin, gain_q12, color;
    int32_t live;
} dk_voice_t;

static int32_t dk_key(int32_t note)              /* DUNGEON: a key -> its index in DK_KEY_* (folded by octaves) */
{
    while (note < DK_KEY_LO) note += 12;
    while (note > DK_KEY_HI) note -= 12;
    return note - DK_KEY_LO;
}
static inline uint32_t dk_rand(dk_voice_t *v)
{
    uint32_t x = v->rng;
    x ^= x << 13; x ^= x >> 17; x ^= x << 5;
    return v->rng = x;
}
static inline int32_t dk_sine(uint32_t ph)       /* sin, Q15, a full cycle over 2^32 (SINE[1025], interpolated) */
{
    uint32_t i = ph >> 22, fr = (ph >> 7) & 32767u;
    int32_t a = SINE[i], b = SINE[(i + 1u) & 1023u];
    return a + (((b - a) * (int32_t)fr) >> 15);
}
/* Hz x 16 -> a phase increment (2^32 / 44100 = 97391.55; x 1024 / 16 = 6233059) */
static inline uint32_t dk_hz_inc(uint32_t f_q4) { return (uint32_t)(((uint64_t)f_q4 * 6233059u) >> 10); }
static inline int32_t dk_k(int32_t t60, int32_t shift) { return DK_T60K[clamp(t60 + shift, 0, 127)]; }
static inline int32_t dk_mul24(int32_t a, int32_t k) { return (int32_t)(((int64_t)a * k) >> 24); }
static inline uint32_t dk_scale_inc(uint32_t inc, uint32_t q12) { return (uint32_t)(((uint64_t)inc * q12) >> 12); }

/* a strike (g8: its force, 0..255): the partials ring anew over what still rings, the noise too */
static void dk_strike(dk_voice_t *v, int32_t g8)
{
    const dk_def_t *d = v->d;
    int32_t i, g = (v->vel_q15 * g8) >> 8;      /* Q15 */
    for (i = 0; i < d->np; i++) {
        int32_t a = d->amp_q15[i];
        if (i > 0)                              /* COLOR (and the velocity, but for vel_bright 0): the upper partials */
            a = (a * clamp(16384 + v->color * 192 + (d->vel_bright ? v->vel_q15 >> 2 : 8192), 2048, 49152)) >> 15;
        v->amp[i] = clamp(v->amp[i] + (((a * g) >> 15) << 9), 0, 1 << 24);
        if (d->jitter)                          /* chains: each link sounds otherwise (±20 %) */
            v->jf[i] = 4096 + (int32_t)(dk_rand(v) >> 20) * 2 / 5 - 819;
    }
    if (d->jitter) {                            /* .. its clank too: the filter ±1 octave, the force ±30 % */
        int32_t c = d->ncut + v->color * 40 + (int32_t)(dk_rand(v) >> 20) * 7 / 4 - 3584;
        tsvf_coef_k(&v->f, c, v->fk);
        g = (g * (179 + (int32_t)(dk_rand(v) >> 24) * 154 / 255)) >> 8;
    }
    if (d->clev)                                /* the attack (mallet): the velocity counts there without the curve */
        v->cenv = clamp(v->cenv + ((d->clev * (v->vlin * g8 >> 8)) >> 6), 0, 1 << 24);
    v->npeak = (d->nlev * g) >> 6;              /* Q24 */
    if (d->natk)
        v->natk_left = d->natk;
    else
        v->nenv = clamp(v->nenv + v->npeak, 0, 1 << 24);
}

static void dk_set_vel(dk_voice_t *v, int32_t vel)   /* vel 1..127 */
{
    const dk_def_t *d = v->d;
    v->vel_q15 = 2048 + clamp(vel, 1, 127) * 254;
    v->vel_q15 = v->vel_q15 > 32767 ? 32767 : v->vel_q15;
    if (!d->vel_linear)
        v->vel_q15 = (v->vel_q15 * (v->vel_q15 >> 1)) >> 14;   /* the soft strikes softer */
    v->vlin = 4096 + clamp(vel, 1, 127) * 226;
}

/* a note: the key, its velocity (1..127), the knobs p (KIT, TUNE, DECAY, COLOR); key_inc: the key's own phase
 * increment (tuned, the melodic kits'), 0 to take it from the key */
static void dk_begin(dk_voice_t *v, int32_t note, int32_t vel, const int32_t *p, uint32_t key_inc)
{
    int32_t kit = clamp(p[0], 0, DK_NKIT - 1), tune = clamp(p[1], 0, 48) - 24;
    int32_t dshift = (clamp(p[2], 0, 127) - 64) / 2, i;
    uint32_t f0 = 0, base;
    const dk_def_t *d;
    note = clamp(note, 0, 127);
    if (kit == 0) {
        int32_t k = dk_key(note);
        d = &DK_DEF[DK_KEY_DEF[k]];
        f0 = DK_KEY_F0[k] ? DK_KEY_F0[k] : d->f0_q4;
    } else {
        d = &DK_DEF[DK_KIT_DEF[kit]];
    }
    v->d = d;
    if (f0) {
        base = dk_hz_inc(f0);
    } else if (key_inc) {
        base = key_inc;
    } else {                                    /* the key's pitch (A 69 = 440 Hz) */
        int32_t s = note - 69, oct = 0;
        while (s < -24) { s += 12; oct--; }
        while (s > 24) { s -= 12; oct++; }
        f0 = (uint32_t)(((uint64_t)(440u * 16u) * (uint32_t)DK_SEMI_Q16[s + 24]) >> 16);
        f0 = oct >= 0 ? f0 << oct : f0 >> -oct;
        base = dk_hz_inc(f0);
    }
    if (!d->fixed && tune)
        base = (uint32_t)(((uint64_t)base * (uint32_t)DK_SEMI_Q16[tune + 24]) >> 16);
    for (i = 0; i < DK_NP; i++) {
        v->ph[i] = (uint32_t)i * 0x9E3779B9u;   /* the phases spread: no peak at the strike */
        v->amp[i] = 0;
        v->inc0[i] = v->inc[i] = i < d->np ? dk_scale_inc(base, d->ratio_q12[i]) : 0u;
        v->k[i] = i < d->np ? dk_k(d->t60[i], dshift) : 0;
        v->jf[i] = 4096;
        v->sph[i] = (uint32_t)i * 0x6A09E667u;
    }
    for (i = 0; i < DK_NM; i++)
        v->mph[i] = (uint32_t)i * 0x3C6EF372u;
    v->bloom = 1 << 24;
    v->kbloom = dk_k(d->bloom_t60, 0);
    v->glide = 1 << 24;
    v->kglide = dk_k(d->pglide, 0);
    v->pstart = d->pstart_q12;
    v->nenv = 0;
    v->nk = dk_k(d->nt60, dshift);
    v->natk = d->natk;
    v->natk_left = 0;
    v->color = clamp(p[3], 0, 127) - 64;
    v->fk = 8192 - clamp(d->nres, 0, 127) * 7600 / 127;   /* damping Q12 (as tsvf_coef) */
    tsvf_coef_k(&v->f, d->ncut + v->color * 40 + ((clamp(vel, 1, 127) - 100) * 24), v->fk);
    v->ic1 = v->ic2 = 0;
    v->cenv = 0;
    v->ck = dk_k(d->ct60, dshift / 2);
    v->cfk = 8192 - clamp(d->cres, 0, 127) * 7600 / 127;
    tsvf_coef_k(&v->cf, d->ccut + v->color * 40, v->cfk);
    v->cic1 = v->cic2 = 0;
    v->rng = 0x2545F491u ^ ((uint32_t)note * 2654435761u) ^ (uint32_t)vel;
    dk_set_vel(v, vel);
    v->gain_q12 = d->gain_q12;
    v->blk = 0;
    v->live = 1;
    v->hit = 0;
    dk_strike(v, DK_HIT_GAIN[d->hits][0]);
    v->hit = 1;
    v->next_hit = d->nh > 1 ? DK_HIT_BLK[d->hits][1] : 0;
}

/* the same key again while it rings: struck anew, the sound still ringing under it */
static void dk_restrike(dk_voice_t *v, int32_t vel)
{
    if (!v->d)
        return;
    dk_set_vel(v, vel);
    v->live = 1;
    v->hit = 0;
    v->blk = 0;
    dk_strike(v, DK_HIT_GAIN[v->d->hits][0]);
    v->hit = 1;
    v->next_hit = v->d->nh > 1 ? DK_HIT_BLK[v->d->hits][1] : 0;
}

/* DK_CTL frames into y (Q15, written); returns 0 once the voice is silent */
static int32_t dk_block(dk_voice_t *v, int32_t *y)
{
    const dk_def_t *d = v->d;
    int32_t i, j, any = 0, a0[DK_NP], a1[DK_NP], n0, n1, b0, b1;
    for (j = 0; j < DK_CTL; j++)
        y[j] = 0;
    if (!v->live || !d)
        return 0;
    while (v->hit < d->nh && v->next_hit <= v->blk) {   /* the further strikes */
        dk_strike(v, DK_HIT_GAIN[d->hits][v->hit]);
        v->hit++;
        if (v->hit < d->nh)                     /* chains: a little early or late (0 .. 20 ms) */
            v->next_hit = DK_HIT_BLK[d->hits][v->hit] + (d->jitter ? (int32_t)(dk_rand(v) >> 27) : 0);
    }
    if (v->pstart != 4096) {                    /* the pitch glide: inc0 x (1 + (start - 1) x glide) */
        int32_t m = 4096 + (int32_t)(((int64_t)(v->pstart - 4096) * v->glide) >> 24);   /* Q12 */
        for (i = 0; i < d->np; i++)
            v->inc[i] = dk_scale_inc(v->inc0[i], (uint32_t)m);
        v->glide = dk_mul24(v->glide, v->kglide);
    } else {
        for (i = 0; i < d->np; i++)
            v->inc[i] = v->inc0[i];
    }
    if (d->jitter)
        for (i = 0; i < d->np; i++)
            v->inc[i] = dk_scale_inc(v->inc[i], (uint32_t)v->jf[i]);
    if (d->shimmer_q15) {                       /* shimmer: each partial wavers at its own pace (0.2 .. 1.6 Hz), more
                                                 * as the gong opens */
        int32_t depth = d->shimmer_q15 + (int32_t)(((int64_t)d->shimmer_q15 * ((1 << 24) - v->bloom)) >> 24);
        for (i = 0; i < d->np; i++) {
            int32_t w = (dk_sine(v->sph[i]) * depth) >> 15;       /* Q15 */
            v->inc[i] = v->inc[i] + (uint32_t)(((int64_t)(int32_t)(v->inc[i] >> 8) * w) >> 7);
            v->sph[i] += 623000u + (uint32_t)i * 560000u;
        }
    }
    b0 = v->bloom;                              /* the block's envelopes: start a0, end a1 */
    b1 = dk_mul24(b0, v->kbloom);
    v->bloom = b1;
    for (i = 0; i < d->np; i++) {
        int32_t open0 = (1 << 24) - (int32_t)(((int64_t)b0 * d->bloom[i]) >> 8);
        int32_t open1 = (1 << 24) - (int32_t)(((int64_t)b1 * d->bloom[i]) >> 8);
        int32_t na = dk_mul24(v->amp[i], v->k[i]);
        a0[i] = dk_mul24(v->amp[i], open0) >> 9;           /* Q15 */
        a1[i] = dk_mul24(na, open1) >> 9;
        v->amp[i] = na;
        any |= na > DK_SILENT;
    }
    n0 = v->nenv;
    if (v->natk_left > 0) {                     /* a noise that swells (the gong's wash) */
        v->nenv = clamp(v->nenv + v->npeak / (v->natk ? v->natk : 1), 0, 1 << 24);
        v->natk_left--;
    } else {
        v->nenv = dk_mul24(v->nenv, v->nk);
    }
    n1 = v->nenv;
    any |= n1 > DK_SILENT || v->natk_left > 0 || v->hit < d->nh;
    for (j = 0; j < DK_CTL; j++) {
        int32_t s = 0;
        for (i = 0; i < d->np; i++) {
            int32_t a = a0[i] + (((a1[i] - a0[i]) * j) >> 5);
            s += (dk_sine(v->ph[i]) * a) >> 15;
            v->ph[i] += v->inc[i];
        }
        if (d->nlev || d->mlev) {
            int32_t na = (n0 + (((n1 >> 8) - (n0 >> 8)) * j >> 5 << 8)) >> 9;   /* Q15 */
            int32_t nz = (int32_t)(dk_rand(v) >> 17) - 16384, x;
            if (d->mlev) {
                int32_t m = 0, q;
                for (q = 0; q < DK_NM; q++) {
                    m += (v->mph[q] & 0x80000000u) ? 4096 : -4096;
                    v->mph[q] += DK_METAL_INC[q];
                }
                nz += (m * d->mlev) >> 14;
            }
            x = tsvf_any(&v->f, v->fk, d->ntype, nz, &v->ic1, &v->ic2);
            s += (x * na) >> 14;
        }
        y[j] = (s * v->gain_q12) >> 12;
    }
    {                                           /* the attack: its own noise, its own filter */
        int32_t c0 = v->cenv, c1 = dk_mul24(v->cenv, v->ck);
        v->cenv = c1;
        any |= c1 > DK_SILENT;
        if (c0 > DK_SILENT)
            for (j = 0; j < DK_CTL; j++) {
                int32_t ca = (c0 + (((c1 >> 8) - (c0 >> 8)) * j >> 5 << 8)) >> 9;
                int32_t z = (int32_t)(dk_rand(v) >> 17) - 16384;
                int32_t x = tsvf_any(&v->cf, v->cfk, d->ctype, z, &v->cic1, &v->cic2);
                y[j] += (((x * ca) >> 14) * v->gain_q12) >> 12;
            }
    }
    v->blk++;
    if (!any)
        v->live = 0;
    return v->live;
}

#ifndef DK_STANDALONE
/* ---- GR!MM: the engine (voices.c's engine_t), a slot a voice */
#define DRUM_LV 11300                           /* a voice's level (Q15): 3 dB under PHYS's strikes (its >> 14), a kit
                                                 * struck hard, chords of it, under SPACE's knee (tests/level_test.py) */
static dk_voice_t dk_slot[NV];
static volatile uint32_t dk_hits[NT];           /* audio: a DUNGEON key struck on track t (+ 1), */
static volatile uint8_t dk_hit_name[NT];        /* its name (DK_NAME + 1); main loop: the header says it */

static int32_t dk_vel(const voice_t *v)         /* the voice's velocity (1..127): VELOCITY ON's, else 127 */
{
    uint32_t w = vc_wvel[v - vc], x = 0, b = 1u << 14;
    if (!w)
        return 127;
    w = w * 16129u / 255u;                      /* back from (v / 127)^2 x 255 (grimm.c): v^2 */
    while (b > w) b >>= 2;
    while (b) {                                 /* integer square root */
        if (w >= x + b) { w -= x + b; x = (x >> 1) + b; }
        else x >>= 1;
        b >>= 2;
    }
    return clamp((int32_t)x, 1, 127);
}
static void drum_begin(voice_t *v)              /* a note from silence (voice_begin: vc_wvel holds its velocity) */
{
    const volatile int32_t *tp = trk[v->trk].p[ENG_DRUM];
    int32_t p[4] = {tp[0], tp[1], tp[2], tp[3]};
    uint32_t t = v->trk % NT;
    dk_begin(&dk_slot[v - vc], v->note, dk_vel(v), p, clamp(p[0], 0, DK_NKIT - 1) ? vinc(VP16(v)) : 0u);
    if (!clamp(p[0], 0, DK_NKIT - 1)) {
        dk_hit_name[t] = (uint8_t)(DK_KEY_NAME[dk_key((int32_t)(v->note & 127u))] + 1u);
        dk_hits[t]++;
    }
}
static void drum_restrike(voice_t *v)           /* the same key again (voices.c env_tick) */
{
    uint32_t t = v->trk % NT;
    dk_restrike(&dk_slot[v - vc], dk_vel(v));
    if (!clamp(trk[t].p[ENG_DRUM][0], 0, DK_NKIT - 1)) dk_hits[t]++;
}
static int drum_live(const voice_t *v) { return dk_slot[v - vc].live; }
static void drum_block(voice_t *v, const volatile int32_t *p, int32_t *mono, int32_t amp0, int32_t amp1)
{
    int32_t y[DK_CTL], i, a0 = amp_lv(amp0, DRUM_LV), damp = amp_lv(amp1, DRUM_LV) - a0;
    (void)p;                                    /* (the knobs count at the strike) */
    dk_block(&dk_slot[v - vc], y);
    for (i = 0; i < DK_CTL; i++) {
        int32_t s = y[i], a = s < 0 ? -s : s;
        if (a > 24000) {                        /* soft knee: only peaks saturate (as PHYS) */
            a = 24000 + (softclip(clamp(a - 24000, 0, 1 << 20) * 2) >> 1);
            s = s < 0 ? -a : a;
        }
        mono[i] += (int32_t)(((int64_t)s * amp_at(a0, damp, i)) >> 15);   /* (Q15 << PB) */
    }
}
static void drum_text(const volatile int32_t *p, uint32_t k, char *s)   /* parameter k as the screen shows it */
{
    int32_t v = p[k];
    switch (k) {
    case 0: put_s(s, DK_KIT_NAME[clamp(v, 0, DK_NKIT - 1)]); return;
    case 1:
        v = clamp(v, 0, 48) - 24;
        if (v > 0) *s++ = '+';
        if (v < 0) *s++ = '-', v = -v;
        put_s(put_u(s, (uint32_t)v), v ? " ST" : "");
        return;
    default:                                    /* DECAY, COLOR: -64 .. +63 around "as made" */
        v = clamp(v, 0, 127) - 64;
        if (v > 0) *s++ = '+';
        if (v < 0) *s++ = '-', v = -v;
        put_u(s, (uint32_t)v);
        return;
    }
}
static const engine_t DRUM_ENGINE = {"DRUM", {"KIT", "TUNE", "DECAY", "COLOR"}, {DK_NKIT - 1, 48, 127, 127},
                                     drum_begin, drum_block, drum_text};
#endif
