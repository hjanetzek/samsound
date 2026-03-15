/*
 * SAM8905 DSP Interpreter — C accelerated hot loop
 *
 * Ports execute_instruction() and execute_frame() from sam8905_interpreter.py
 * for ~10-50x speedup over pure Python. Called via ctypes from Python wrapper.
 *
 * Build:
 *   gcc -shared -fPIC -O2 -std=c99 -o libsam8905_interp.so sam8905_interp_c.c -lm
 */

#include <stdint.h>
#include <string.h>
#define _USE_MATH_DEFINES
#include <math.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

#define MASK19  0x7FFFF
#define MASK12  0xFFF
#define MAX_SLOTS 16
#define DRAM_SIZE 256
#define ARAM_SIZE 256

/* ---- State structure (must match ctypes layout in sam8905_interp_c.py) ---- */

typedef struct {
    int32_t a;           /* 19-bit A register */
    int32_t b;           /* 19-bit B register */
    int32_t x;           /* 12-bit X (waveform multiplier input) */
    int32_t y;           /* 12-bit Y (bus multiplier input) */
    int32_t phi;         /* 12-bit phase register */
    int32_t wf;          /* 9-bit waveform select */
    int32_t mul_result;  /* 19-bit multiplication result */

    int32_t carry;
    int32_t clear_rqst;
    int32_t int_mod;

    int32_t mix_l;       /* 3-bit left attenuation */
    int32_t mix_r;       /* 3-bit right attenuation */

    int32_t l_acc;       /* left accumulator */
    int32_t r_acc;       /* right accumulator */

    int32_t control_reg; /* bit 3 = SSR sample rate select */

    int32_t dram[DRAM_SIZE]; /* 256 x 19-bit words */
    int32_t aram[ARAM_SIZE]; /* 256 x 15-bit instructions */
} SAM8905State;

/* ---- Lookup tables ---- */

static const int32_t MIX_ATTEN[8] = {0, 16, 32, 64, 128, 256, 512, 1024};

static const int32_t CONSTANTS[16] = {
    0x001, 0x081, 0x101, 0x181, 0x201, 0x281, 0x301, 0x381,
    0x401, 0x481, 0x501, 0x581, 0x601, 0x681, 0x701, 0x781
};

static int32_t sin_table[4096];
static int sin_table_ready = 0;

static void init_sin_table(void) {
    if (sin_table_ready) return;
    for (int i = 0; i < 4096; i++) {
        double angle = (M_PI / 2048.0) * i + (M_PI / 4096.0);
        sin_table[i] = (int32_t)(0.71875 * sin(angle) * 2048.0);
    }
    sin_table_ready = 1;
}

/* ---- Inline helpers ---- */

static inline int32_t sign_extend_12(int32_t val) {
    return (val & 0x800) ? (val | ~0xFFF) : val;
}

static inline int32_t sign_extend_19(int32_t val) {
    return (val & 0x40000) ? (val | ~MASK19) : val;
}

/* ---- Internal waveform generation ---- */

static int32_t get_waveform_internal(int32_t wf, int32_t phi, int32_t mad) {
    phi &= MASK12;

    /* Z bit = zero output */
    if (wf & 0x08) return 0;

    int ramp_mode = (wf & 0x80) != 0;
    int invert = (wf & 0x40) != 0;
    int sel = (wf >> 4) & 3;
    int32_t result;

    if (!ramp_mode) {
        /* R=0: Sinus wave (table lookup) */
        result = sin_table[phi];
    } else {
        /* R=1: Ramps based on SEL bits */
        switch (sel) {
        case 0: /* 2x PHI triangle */
            if (phi < 1024)        result = phi * 2;
            else if (phi < 3072)   result = (phi * 2) - 4096;
            else                   result = (phi * 2) - 8192;
            break;
        case 1: /* Constant from MAD */
            result = CONSTANTS[mad & 0xF];
            break;
        case 2: /* PHI ramp */
            result = (phi < 2048) ? phi : phi - 4096;
            break;
        case 3: /* PHI/2 ramp */
            result = (phi < 2048) ? phi / 2 : (phi / 2) - 2048;
            break;
        default:
            result = 0;
        }
    }

    /* Apply I bit: inversion */
    if (invert) {
        result = -result;
        result = ((result + 2048) & 0xFFF) - 2048;
    }

    return result;
}

/* ---- Core execution ---- */

/**
 * Execute a single instruction.
 *
 * Returns 1 if WACC fired, 0 otherwise.
 * When WACC fires, *wacc_l and *wacc_r receive the L/R contributions.
 */
static int execute_instruction(SAM8905State *s, int slot_idx, int32_t inst, int pc,
                               int32_t *wacc_l, int32_t *wacc_r) {
    int mad = (inst >> 11) & 0xF;
    int emitter_sel = (inst >> 9) & 0x3;
    int wsp = (inst & 0x100) != 0;
    int dram_addr = (slot_idx << 4) | mad;

    /* Emitter: determine bus value */
    int32_t bus;
    switch (emitter_sel) {
    case 0: bus = s->dram[dram_addr]; break;               /* RM */
    case 1: bus = (s->a + s->b) & MASK19; break;           /* RADD */
    case 2: bus = s->mul_result; break;                     /* RP */
    default: bus = 0; break;                                /* RSP */
    }

    /* Carry (latched at instruction start, frozen for cycle) */
    int32_t sum_val = s->a + s->b;
    if (!(s->b & 0x40000)) {
        s->carry = sum_val > MASK19;
    } else {
        s->carry = ((sum_val & MASK19) & 0x40000) == 0;
    }

    /* WA (bit 7) */
    if (!(inst & 0x80)) {
        int wphi_active = !(inst & 0x10);
        if (wsp && !wphi_active) {
            /* WA WSP special logic */
            int32_t wave = (bus >> 9) & 0x1FF;
            int32_t final_wave = bus & 0x1FF;
            int end_bit = (bus & 0x40000) != 0;
            int wf_match = (wave == final_wave);

            if (!s->carry) {
                s->a = 0; s->clear_rqst = 0; s->int_mod = 1;
            } else if (!wf_match) {
                s->a = 0x200; s->clear_rqst = 0; s->int_mod = 1;
            } else {
                s->a = 0; s->int_mod = 1; s->clear_rqst = end_bit;
            }
        } else {
            /* Normal WA */
            s->a = bus;
            s->clear_rqst = 1;
            s->int_mod = 0;
        }
    }

    /* WB (bit 6) */
    if (!(inst & 0x40)) {
        s->b = bus;
    }

    /* WM (bit 5) */
    if (!(inst & 0x20)) {
        int write_enable = 1;
        if (wsp) {
            if (!s->clear_rqst) write_enable = 0;
            else if (s->carry) write_enable = 0;
        }
        if (write_enable) {
            s->dram[dram_addr] = bus;
        }
    }

    /* WPHI (bit 4) */
    if (!(inst & 0x10)) {
        s->phi = (bus >> 7) & MASK12;
        if (wsp) s->wf = 0x100;
    }

    /* clearB (bit 2) — no waveform_write callback in C version */
    if (!(inst & 0x04)) {
        s->b = 0;
    }

    /* WWF (bit 1) */
    if (!(inst & 0x02)) {
        s->wf = (bus >> 9) & 0x1FF;
    }

    /* WACC (bit 0) */
    int wacc_fired = 0;
    if (!(inst & 0x01)) {
        int32_t signed_mul = sign_extend_19(s->mul_result);
        int32_t lc = (signed_mul * MIX_ATTEN[s->mix_l]) >> 10;
        int32_t rc = (signed_mul * MIX_ATTEN[s->mix_r]) >> 10;
        s->l_acc += lc;
        s->r_acc += rc;
        *wacc_l = lc;
        *wacc_r = rc;
        wacc_fired = 1;
    }

    /* WXY (bit 3) — also triggers multiply */
    if (!(inst & 0x08)) {
        s->y = (bus >> 7) & MASK12;

        int32_t wf = s->wf;
        int32_t phi = s->phi;
        if (wf & 0x100) {
            /* Internal waveform */
            if (wf & 0x08) {
                s->x = 0;
            } else if (!(wf & 0x80)) {
                /* Sinus (most common) */
                s->x = sin_table[phi] & MASK12;
            } else {
                /* Ramp modes */
                s->x = get_waveform_internal(wf, phi, mad) & MASK12;
            }
        } else {
            /* External waveform — no callback, return 0 */
            s->x = 0;
        }

        if (wsp) {
            s->mix_l = (bus >> 3) & 0x7;
            s->mix_r = bus & 0x7;
        }

        /* Multiply */
        int32_t x_signed = sign_extend_12(s->x);
        int32_t y_signed = sign_extend_12(s->y);
        s->mul_result = ((x_signed * y_signed + 8) >> 4) & MASK19;
    }

    return wacc_fired;
}

/* ---- Public API ---- */

void sam8905_init(SAM8905State *s) {
    init_sin_table();
    memset(s, 0, sizeof(*s));
}

void sam8905_execute_frame(SAM8905State *s, int32_t *l_out, int32_t *r_out) {
    s->l_acc = 0;
    s->r_acc = 0;

    int ssr_mode = (s->control_reg & 0x08) != 0;
    int32_t wl, wr; /* dummy WACC outputs */

    for (int slot = 0; slot < MAX_SLOTS; slot++) {
        int32_t param15 = s->dram[(slot << 4) | 15];
        if (param15 & 0x800) continue; /* IDLE */

        int pc_start, inst_count;
        if (ssr_mode) {
            int alg = (param15 >> 9) & 0x3;
            pc_start = alg << 6;
            inst_count = 64;
        } else {
            int alg = (param15 >> 8) & 0x7;
            pc_start = alg << 5;
            inst_count = 32;
        }

        /* Execute instructions (skip last 2 reserved) */
        int n = inst_count - 2;
        int32_t *aram_base = &s->aram[pc_start];
        for (int pc = 0; pc < n; pc++) {
            execute_instruction(s, slot, aram_base[pc], pc, &wl, &wr);
        }
    }

    *l_out = s->l_acc >> 9;
    *r_out = s->r_acc >> 9;
}

/**
 * Execute one frame with per-PC WACC contribution capture.
 *
 * wacc_out: caller-provided array of (max_pc * 2) int32_t, laid out as
 *           [pc0_L, pc0_R, pc1_L, pc1_R, ...]. Only entries where WACC
 *           fired are non-zero; rest are zeroed.
 * max_pc:   number of PC slots in wacc_out (typically 30 for 44.1kHz).
 *
 * Captures contributions from ALL active slots (they share the accumulator).
 */
void sam8905_execute_frame_wacc(SAM8905State *s, int32_t *l_out, int32_t *r_out,
                                int32_t *wacc_out, int32_t max_pc) {
    s->l_acc = 0;
    s->r_acc = 0;
    memset(wacc_out, 0, max_pc * 2 * sizeof(int32_t));

    int ssr_mode = (s->control_reg & 0x08) != 0;

    for (int slot = 0; slot < MAX_SLOTS; slot++) {
        int32_t param15 = s->dram[(slot << 4) | 15];
        if (param15 & 0x800) continue;

        int pc_start, inst_count;
        if (ssr_mode) {
            int alg = (param15 >> 9) & 0x3;
            pc_start = alg << 6;
            inst_count = 64;
        } else {
            int alg = (param15 >> 8) & 0x7;
            pc_start = alg << 5;
            inst_count = 32;
        }

        int n = inst_count - 2;
        int32_t *aram_base = &s->aram[pc_start];
        for (int pc = 0; pc < n; pc++) {
            int32_t wl, wr;
            if (execute_instruction(s, slot, aram_base[pc], pc, &wl, &wr)) {
                if (pc < max_pc) {
                    wacc_out[pc * 2] += wl;
                    wacc_out[pc * 2 + 1] += wr;
                }
            }
        }
    }

    *l_out = s->l_acc >> 9;
    *r_out = s->r_acc >> 9;
}

/**
 * Execute one slot's algorithm, capturing its accumulator delta and per-PC WACC.
 *
 * Caller must zero l_acc/r_acc before the first slot, then call slots in order
 * (0..15) so register state carries over like real hardware.
 *
 * slot_l/slot_r: this slot's total L/R accumulator contribution (raw, not >>9).
 * wacc_out:      per-PC WACC contributions [pc0_L, pc0_R, pc1_L, ...].
 * max_pc:        number of PC entries in wacc_out.
 */
void sam8905_execute_slot(SAM8905State *s, int slot_idx,
                          int32_t *slot_l, int32_t *slot_r,
                          int32_t *wacc_out, int32_t max_pc) {
    int32_t l_before = s->l_acc;
    int32_t r_before = s->r_acc;
    memset(wacc_out, 0, max_pc * 2 * sizeof(int32_t));

    int ssr_mode = (s->control_reg & 0x08) != 0;
    int32_t param15 = s->dram[(slot_idx << 4) | 15];

    int pc_start, inst_count;
    if (ssr_mode) {
        int alg = (param15 >> 9) & 0x3;
        pc_start = alg << 6;
        inst_count = 64;
    } else {
        int alg = (param15 >> 8) & 0x7;
        pc_start = alg << 5;
        inst_count = 32;
    }

    int n = inst_count - 2;
    int32_t *aram_base = &s->aram[pc_start];
    for (int pc = 0; pc < n; pc++) {
        int32_t wl, wr;
        if (execute_instruction(s, slot_idx, aram_base[pc], pc, &wl, &wr)) {
            if (pc < max_pc) {
                wacc_out[pc * 2] = wl;
                wacc_out[pc * 2 + 1] = wr;
            }
        }
    }

    *slot_l = s->l_acc - l_before;
    *slot_r = s->r_acc - r_before;
}

void sam8905_run_n_frames(SAM8905State *s, int n_frames, int32_t *output) {
    for (int i = 0; i < n_frames; i++) {
        int32_t l, r;
        sam8905_execute_frame(s, &l, &r);
        output[i * 2] = l;
        output[i * 2 + 1] = r;
    }
}
