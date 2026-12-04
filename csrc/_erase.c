/*
 * _erase.c -- C implementation of erase.erase()
 *
 *   erase(seq, value, /) -> int
 *
 * Remove every occurrence of `value` from the mutable sequence `seq`, in
 * place, and return how many items were removed (0 if none; it never raises
 * "not found").
 *
 * Semantics (the pure-Python implementation in erase/_pure.py agrees):
 *   - An item x is removed iff `x is value or x == value`, evaluated like
 *     PyObject_RichCompareBool(x, value, Py_EQ): identity first, then
 *     x == value with the ITEM ON THE LEFT, result truth-tested -- the test
 *     list.remove(), list.count() and `in` use.  Each item is compared exactly
 *     once, in index order.  The result equals seq.count(value) taken before
 *     the call; kept items keep their order and the same object is mutated.
 *   - Atomic on error: if a comparison (or its truth test) raises, the
 *     exception propagates and seq is unchanged.
 *   - If seq's length changed while comparisons ran Python code (re-entrant
 *     __eq__, __del__, other threads), or a slot about to be removed no longer
 *     holds the very object that compared equal: RuntimeError("list modified
 *     during erase()"), seq unchanged by us.  Kept positions are filled from
 *     the list's current contents.  An item is never removed unless it
 *     compared equal.
 *   - Dispatch: an exact list, or a list subclass that does not override
 *     __setitem__/__delitem__ (its mp_ass_subscript is list's, and so is its
 *     sq_ass_item if it is a static type), is handled here on the list
 *     storage.  Anything else goes to
 *     erase._pure._erase_generic(seq, value), which honours the object's own
 *     methods and raises TypeError for non-mutable sequences.
 *   - After removing most items, memory is given back like list_resize()
 *     would (GIL builds).
 *
 * Algorithm: two passes, O(n) comparisons, no temporary list; kept items are
 * never INCREF'd/DECREF'd (they only slide down).
 *
 *   Pass 1 (scan): compare every item and record matches in a bitmap.  This
 *     is the only phase that can run Python code (__eq__, __bool__).  The
 *     list is untouched and fully valid while it runs.  The scan is one loop
 *     per kind of value (value constants hoisted); its inner loop never calls
 *     out -- it stops at an item whose comparison needs a call, which is made
 *     outside it, and then re-reads the list.  Bitmap words are built in a
 *     register, 64 items at a time.
 *   Guard: nothing at all happens until the first comparison that may run
 *     Python code.  Right before it, we take strong references to the list,
 *     the value, this module and every object that compared equal so far
 *     (still in place: no Python code has run yet), and from then on to every
 *     match found before the next such comparison.  After the scan we check that the
 *     size is unchanged and that every slot we are about to clear still holds
 *     the object that compared equal (we own a reference, so its address
 *     cannot have been reused).  Matches after the last such comparison need
 *     no reference: no Python code runs between them and pass 2.
 *   Pass 2 (compact): pure pointer moves, no Python code: kept items slide
 *     down (runs of kept items with memmove, other bitmap words split
 *     branch-free), references to removed items go to a recycle buffer, the
 *     size is updated (and on GIL builds a mostly-empty buffer is shrunk),
 *     and only then are the removed references released -- their __del__ may
 *     run arbitrary code and must see a consistent list.  Same order of
 *     operations as CPython's list_ass_slice.  The result object is created
 *     before pass 2, so nothing can fail once the list has been changed.
 *
 * Equality fast paths (no Python code can run):
 *   - identity first (implicit where equal contents imply it);
 *   - same exact type str / int / float / bytes: compared directly in C;
 *   - exact int value vs exact bool / float item, exact float value vs exact
 *     int item, when the int is exact as a double: the arithmetic CPython's
 *     long_richcompare / float_richcompare do, inline;
 *   - exact builtin types of different "families" (str / numbers / None /
 *     tuple / list / dict) are never equal, so e.g. removing None from a list
 *     of str and int never calls a comparison at all;
 *   - exact numbers of different types (int vs complex ...): CPython's own
 *     comparison, which is pure C.
 * Everything else goes through PyObject_RichCompareBool with the item
 * INCREF'd around the call, exactly as list.count() does.
 *
 * Free-threaded builds: the list is locked with Py_BEGIN_CRITICAL_SECTION
 * (released by CPython whenever Python code we call blocks -- hence the same
 * guard), slots are published with release stores like CPython's own list
 * code, and ob_item is never reallocated (its allocation is private there).
 *
 * Portable C99 for GCC, Clang and MSVC, 32- and 64-bit, CPython 3.9-3.15
 * including free-threaded builds.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

/* ------------------------------------------------------------------------ */
/* Portability                                                              */
/* ------------------------------------------------------------------------ */

#if PY_VERSION_HEX < 0x030D0000
#  ifndef Py_BEGIN_CRITICAL_SECTION
     /* No critical sections before 3.13: the GIL serialises us. */
#    define Py_BEGIN_CRITICAL_SECTION(op) {
#    define Py_END_CRITICAL_SECTION() }
#  endif
#elif defined(Py_GIL_DISABLED) && !defined(Py_BEGIN_CRITICAL_SECTION)
#  error "free-threaded build without Py_BEGIN_CRITICAL_SECTION (limited API?)"
#endif

#ifdef Py_GIL_DISABLED
/* Other threads may read list slots without the lock: publish slot writes
   with release stores, as CPython's own list code does. */
#  define STORE_SLOT(slot, v) _Py_atomic_store_ptr_release(&(slot), (v))
#else
#  define STORE_SLOT(slot, v) ((slot) = (v))
#endif

#if defined(__GNUC__) || defined(__clang__)
#  define ERASE_LIKELY(x) __builtin_expect(!!(x), 1)
#  define ERASE_UNLIKELY(x) __builtin_expect(!!(x), 0)
#  define ERASE_INLINE inline __attribute__((always_inline))
#  define ERASE_NOINLINE __attribute__((noinline))
#elif defined(_MSC_VER)
#  define ERASE_LIKELY(x) (x)
#  define ERASE_UNLIKELY(x) (x)
#  define ERASE_INLINE __forceinline
#  define ERASE_NOINLINE __declspec(noinline)
#else
#  define ERASE_LIKELY(x) (x)
#  define ERASE_UNLIKELY(x) (x)
#  define ERASE_INLINE inline
#  define ERASE_NOINLINE
#endif

/* popcount / count-trailing-zeros of a uint64_t (ctz: x != 0). */
#if defined(__GNUC__) || defined(__clang__)
#  define ERASE_POPCOUNT64(x) ((Py_ssize_t)__builtin_popcountll(x))
#  define ERASE_CTZ64(x) ((Py_ssize_t)__builtin_ctzll(x))
#else
static ERASE_INLINE Py_ssize_t
erase_popcount64_swar(uint64_t x)
{
    x = x - ((x >> 1) & 0x5555555555555555ULL);
    x = (x & 0x3333333333333333ULL) + ((x >> 2) & 0x3333333333333333ULL);
    x = (x + (x >> 4)) & 0x0F0F0F0F0F0F0F0FULL;
    return (Py_ssize_t)((x * 0x0101010101010101ULL) >> 56);
}
#  if defined(_MSC_VER) && (defined(_M_X64) || defined(_M_ARM64))
#    include <intrin.h>
static ERASE_INLINE Py_ssize_t
erase_ctz64(uint64_t x)
{
    unsigned long i;
    (void)_BitScanForward64(&i, x);
    return (Py_ssize_t)i;
}
#    if defined(_M_X64) && defined(__AVX__)
       /* POPCNT is not part of the x86-64 baseline: only when the build
          targets AVX (every AVX CPU has POPCNT).  Otherwise SWAR. */
#      define ERASE_POPCOUNT64(x) ((Py_ssize_t)__popcnt64(x))
#    else
#      define ERASE_POPCOUNT64(x) erase_popcount64_swar(x)
#    endif
#  else
static ERASE_INLINE Py_ssize_t
erase_ctz64(uint64_t x)
{
    /* de Bruijn multiplication */
    static const unsigned char tab[64] = {
        0, 1, 48, 2, 57, 49, 28, 3, 61, 58, 50, 42, 38, 29, 17, 4,
        62, 55, 59, 36, 53, 51, 43, 22, 45, 39, 33, 30, 24, 18, 12, 5,
        63, 47, 56, 27, 60, 41, 37, 16, 54, 35, 52, 21, 44, 32, 23, 11,
        46, 26, 40, 15, 34, 20, 31, 10, 25, 14, 19, 9, 13, 8, 7, 6,
    };
    return (Py_ssize_t)tab[((x & ((uint64_t)0 - x)) * 0x03F79D71B4CB0A89ULL) >> 58];
}
#    define ERASE_POPCOUNT64(x) erase_popcount64_swar(x)
#  endif
#  define ERASE_CTZ64(x) erase_ctz64(x)
#endif

#define BITS_SMALL 32      /* bitmap words on the stack: lists up to 2048 items */
#define RECYCLE_SMALL 16   /* removed references held on the stack (+1 spare) */
#define GUARD_SMALL 16     /* guarded matches held on the stack */
#define MEMO_MAX_MISSES 8  /* item-type changes per 64 items that count as "mixed" */

enum { K_GENERIC = 0, K_STR, K_INT, K_FLOAT, K_BYTES };
enum { FAM_OTHER = 0, FAM_STR, FAM_NUM, FAM_NONE, FAM_TUPLE, FAM_LIST, FAM_DICT };

/* Exact builtin types whose == against a type of another family is always
   False, decided in C with no Python code, no warnings and no errors.
   bytes/bytearray are deliberately absent: comparing them with str or int
   emits BytesWarning under -b. */
static ERASE_INLINE int
family_of(PyTypeObject *t)
{
    int f = FAM_OTHER;
    f = (t == &PyUnicode_Type) ? FAM_STR : f;
    f = (t == &PyLong_Type || t == &PyFloat_Type ||
         t == &PyBool_Type || t == &PyComplex_Type) ? FAM_NUM : f;
    f = (t == Py_TYPE(Py_None)) ? FAM_NONE : f;
    f = (t == &PyTuple_Type) ? FAM_TUPLE : f;
    f = (t == &PyList_Type) ? FAM_LIST : f;
    f = (t == &PyDict_Type) ? FAM_DICT : f;
    return f;
}

static inline int
kind_of(PyTypeObject *t)
{
    if (t == &PyUnicode_Type) return K_STR;
    if (t == &PyLong_Type) return K_INT;
    if (t == &PyFloat_Type) return K_FLOAT;
    if (t == &PyBytes_Type) return K_BYTES;
    return K_GENERIC;
}

/* Module state (so per module object, hence per interpreter; written once by
   the exec slot, read-only afterwards): a direct-mapped table type -> family
   for the static builtin family types, with a shift chosen so that none of
   them collide.  A lookup is a shift, two loads and a compare instead of a
   chain of compares; it is used for runs of items of mixed types.  The keys
   are static types, shared by all interpreters.  shift == 0: no such shift,
   the table is not used. */
#define FAMTAB_SIZE 64
#define FAMTAB_NTYPES 9
typedef struct {
    unsigned int shift;
    PyTypeObject *type[FAMTAB_SIZE];
    unsigned char fam[FAMTAB_SIZE];
} famtab;

static void
famtab_init(famtab *ft)
{
    PyTypeObject *types[FAMTAB_NTYPES];
    types[0] = &PyUnicode_Type;
    types[1] = &PyLong_Type;
    types[2] = &PyFloat_Type;
    types[3] = &PyBool_Type;
    types[4] = &PyComplex_Type;
    types[5] = Py_TYPE(Py_None);
    types[6] = &PyTuple_Type;
    types[7] = &PyList_Type;
    types[8] = &PyDict_Type;
    for (unsigned int shift = 3; shift < 8 * sizeof(uintptr_t) - 6; shift++) {
        memset(ft, 0, sizeof(*ft));
        size_t k;
        for (k = 0; k < FAMTAB_NTYPES; k++) {
            const size_t idx = ((uintptr_t)types[k] >> shift) & (FAMTAB_SIZE - 1);
            if (ft->type[idx] != NULL) {
                break;
            }
            ft->type[idx] = types[k];
            ft->fam[idx] = (unsigned char)family_of(types[k]);
        }
        if (k == FAMTAB_NTYPES) {
            ft->shift = shift;
            return;
        }
    }
    memset(ft, 0, sizeof(*ft));
}

static ERASE_INLINE int
famtab_family(const famtab *ft, PyTypeObject *t)
{
    const size_t idx = ((uintptr_t)t >> ft->shift) & (FAMTAB_SIZE - 1);
    return ft->type[idx] == t ? (int)ft->fam[idx] : FAM_OTHER;
}

/* How an item of type t (neither the value itself nor of the value's own
   fast-path type) compares with a value of family vfam. */
enum { V_NEVER = 0, V_NUM, V_GENERIC };

static ERASE_INLINE int
verdict_of(const int ofam, const int vfam)
{
    if (vfam == FAM_OTHER) {
        return V_GENERIC;
    }
    return (ofam != FAM_OTHER && ofam != vfam) ? V_NEVER  /* e.g. None vs str */
         : (ofam == FAM_NUM) ? V_NUM            /* both exact numbers: pure C */
         : V_GENERIC;                           /* may run arbitrary Python code */
}

/* --- byte-string equality with the value's bytes preloaded ------------- */
typedef struct {
    const unsigned char *data;
    size_t nbytes;
    uint64_t w0, w1;       /* first/last 8 (or 4/2/1) bytes of the value */
} vbuf;

/* Unaligned loads go through memcpy (compiled to a single load). */
static ERASE_INLINE uint64_t
load_head(const unsigned char *p, size_t nb)
{
    if (nb >= 8) { uint64_t x; memcpy(&x, p, 8); return x; }
    if (nb >= 4) { uint32_t x; memcpy(&x, p, 4); return x; }
    if (nb >= 2) { uint16_t x; memcpy(&x, p, 2); return x; }
    return nb ? p[0] : 0;
}

static ERASE_INLINE uint64_t
load_tail(const unsigned char *p, size_t nb)
{
    if (nb >= 8) { uint64_t x; memcpy(&x, p + nb - 8, 8); return x; }
    if (nb >= 4) { uint32_t x; memcpy(&x, p + nb - 4, 4); return x; }
    if (nb >= 2) { uint16_t x; memcpy(&x, p + nb - 2, 2); return x; }
    return nb ? p[0] : 0;
}

static ERASE_INLINE void
vbuf_init(vbuf *v, const void *data, size_t nbytes)
{
    v->data = (const unsigned char *)data;
    v->nbytes = nbytes;
    v->w0 = load_head(v->data, nbytes);
    v->w1 = load_tail(v->data, nbytes);
}

/* p has exactly v->nbytes readable bytes.  Up to 16 bytes: compare an
   overlapping head and tail word -- never reads outside [p, p + nbytes). */
static ERASE_INLINE int
vbuf_eq(const vbuf *v, const void *p)
{
    if (v->nbytes <= 16) {
        const unsigned char *q = (const unsigned char *)p;
        if (v->nbytes <= 8) {
            return (int)(load_head(q, v->nbytes) == v->w0) &
                   (int)(load_tail(q, v->nbytes) == v->w1);
        }
        uint64_t a, b;
        memcpy(&a, q, 8);
        memcpy(&b, q + v->nbytes - 8, 8);
        return ((a ^ v->w0) | (b ^ v->w1)) == 0;
    }
    return memcmp(p, v->data, v->nbytes) == 0;
}

/* Both exact int (before 3.12, or both not compact): CPython's own int
   comparison, pure C.  1/0, or -1 with an exception set. */
static ERASE_NOINLINE int
int_eq_slow(PyObject *a, PyObject *b)
{
    PyObject *res = PyLong_Type.tp_richcompare(a, b, Py_EQ);
    if (res == NULL) return -1;
    int r = (res == Py_True);
    Py_DECREF(res);
    return r;
}

#if PY_VERSION_HEX >= 0x030C0000
/* Ints in this range are exact as doubles, and are the ones CPython's
   float_richcompare converts directly (nbits <= 48). */
#  define XNUM_LIMIT ((int64_t)1 << 48)
#  define XNUM_OK(x) ((int64_t)(x) > -XNUM_LIMIT && (int64_t)(x) < XNUM_LIMIT)
#endif

/* Value-derived constants of one scan. */
typedef struct {
    PyObject *value;
    int vfam;
    const famtab *ft;       /* fetched when items of mixed types first show up */
    vbuf vb;                /* str / bytes value */
    Py_ssize_t vlen;
    int vk;
    double vd;              /* float value */
#if PY_VERSION_HEX >= 0x030C0000
    int vcompact, vsmall;   /* int value */
    Py_ssize_t vval;
#endif
} vconst;

/* Verdict of the last "other" item type.  Only static builtin types ever get
   V_NEVER / V_NUM; any other type -- whose address could be reused after it
   is freed -- is V_GENERIC, so a stale entry can never give a wrong verdict. */
typedef struct {
    PyTypeObject *t;
    int v;
    int misses;             /* memo misses / type changes in this word */
} memo_state;

/* The guard (see the header comment).  buf == NULL until the first
   comparison that may run Python code; from then on buf[0:len] are strong
   references to the objects that compared equal at indices < hpos, in index
   order (hpos: the index after the last such comparison; -1 before it), and
   we also hold a reference to the module (its state holds the family table)
   and, on GIL builds, to seq and value (free-threaded builds hold those for
   the whole call). */
typedef struct {
    PyObject **buf;
    Py_ssize_t len, cap, hpos;
    PyObject *seq, *value, *module;
    PyObject *small[GUARD_SMALL];
} guard_t;

static ERASE_INLINE void
guard_init(guard_t *g, PyObject *seq, PyObject *value, PyObject *module)
{
    g->buf = NULL;
    g->len = 0;
    g->hpos = -1;
    g->seq = seq;
    g->value = value;
    g->module = module;
}

static ERASE_NOINLINE int
guard_grow(guard_t *g, Py_ssize_t extra)
{
    const Py_ssize_t need = g->len + extra;
    const Py_ssize_t most = Py_SIZE(g->seq) + 1;   /* no more matches than items */
    Py_ssize_t newcap = g->cap * 2;
    if (newcap > most) newcap = most;
    if (newcap < need) newcap = need;
    if ((size_t)newcap > (size_t)PY_SSIZE_T_MAX / sizeof(PyObject *)) {
        PyErr_NoMemory();
        return -1;
    }
    PyObject **nb;
    if (g->buf == g->small) {
        nb = (PyObject **)PyMem_Malloc((size_t)newcap * sizeof(PyObject *));
        if (nb != NULL) {
            memcpy(nb, g->small, (size_t)g->len * sizeof(PyObject *));
        }
    }
    else {
        nb = (PyObject **)PyMem_Realloc(g->buf, (size_t)newcap * sizeof(PyObject *));
    }
    if (nb == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    g->buf = nb;
    g->cap = newcap;
    return 0;
}

/* Before a comparison of items[i] that may run Python code, when matches
   were found since the last one (or this is the first one): take references
   to them.  bits[] holds the matches of the words before i's, acc those of
   i's word; no Python code has run since they compared equal, so items[]
   still holds them. */
static ERASE_NOINLINE int
guard_catch_up(guard_t *g, uint64_t *bits, uint64_t acc,
               PyObject *const *items, Py_ssize_t i)
{
    bits[(size_t)i >> 6] = acc;
    if (g->buf == NULL) {
        /* First time: from now on the list, the value, the module and every
           match so far may lose their last reference. */
        g->buf = g->small;
        g->cap = GUARD_SMALL;
        g->hpos = 0;
        Py_INCREF(g->module);
#ifndef Py_GIL_DISABLED
        Py_INCREF(g->seq);
        Py_INCREF(g->value);
#endif
    }
    Py_ssize_t from = g->hpos;
    while (from < i) {
        const size_t w = (size_t)from >> 6;
        const Py_ssize_t wbase = (Py_ssize_t)(w << 6);
        uint64_t m = bits[w] & (~(uint64_t)0 << (from - wbase));
        if (i - wbase < 64) {
            m &= ((uint64_t)1 << (i - wbase)) - 1;
        }
        if (m != 0) {
            const Py_ssize_t k = ERASE_POPCOUNT64(m);
            if (g->cap - g->len < k && guard_grow(g, k) < 0) {
                return -1;
            }
            do {
                PyObject *const o = items[wbase + ERASE_CTZ64(m)];
                Py_INCREF(o);
                g->buf[g->len++] = o;
                m &= m - 1;
            } while (m != 0);
        }
        from = wbase + 64;
    }
    g->hpos = i;
    return 0;
}

/* After the scan: do the slots of the guarded matches (the first g->len set
   bits) still hold the objects that compared equal? */
static int
guard_verify(const guard_t *g, const uint64_t *bits, PyObject *const *items)
{
    Py_ssize_t r = 0;
    for (size_t w = 0; r < g->len; w++) {
        uint64_t m = bits[w];
        const Py_ssize_t wbase = (Py_ssize_t)(w << 6);
        for (; m != 0 && r < g->len; m &= m - 1, r++) {
            if (items[wbase + ERASE_CTZ64(m)] != g->buf[r]) {
                return 0;
            }
        }
    }
    return 1;
}

/* Drop the guard's references (g->buf != NULL).  __del__ may run. */
static ERASE_NOINLINE void
guard_release(guard_t *g)
{
    for (Py_ssize_t r = g->len - 1; r >= 0; r--) {
        Py_DECREF(g->buf[r]);
    }
    if (g->buf != g->small) {
        PyMem_Free(g->buf);
    }
#ifndef Py_GIL_DISABLED
    Py_DECREF(g->value);
    Py_DECREF(g->seq);
#endif
    Py_DECREF(g->module);
}

/* Comparison of items[i] that may run Python code: PyObject_RichCompareBool
   with the item INCREF'd, as list.count() does.  bits[] holds the matches of
   the words before i's, acc those of i's word.  1 / 0, or -1 with an
   exception set. */
static ERASE_INLINE int
cmp_python(guard_t *g, uint64_t *bits, uint64_t acc, PyObject *const *items,
           Py_ssize_t i)
{
    if (ERASE_UNLIKELY(g->hpos < i) &&
        guard_catch_up(g, bits, acc, items, i) < 0) {
        return -1;
    }
    if (ERASE_UNLIKELY(g->len == g->cap) && guard_grow(g, 1) < 0) {
        return -1;
    }
    PyObject *const obj = items[i];
    Py_INCREF(obj);
    const int eq = PyObject_RichCompareBool(obj, g->value, Py_EQ);
    g->hpos = i + 1;
    if (eq > 0) {
        g->buf[g->len++] = obj;             /* keep our reference */
    }
    else {
        Py_DECREF(obj);
    }
    return eq;
}

/* The comparisons scan_fast() hands back.  1 / 0, or -1 with an exception. */
static ERASE_NOINLINE int
scan_slow(guard_t *g, uint64_t *bits, uint64_t acc, PyObject *const *items,
          Py_ssize_t i, const vconst *c, const int vkind)
{
    PyObject *const obj = items[i];
    PyTypeObject *const t = Py_TYPE(obj);
    if (vkind == K_INT && t == &PyLong_Type) {
#if PY_VERSION_HEX >= 0x030C0000
        /* Ints are normalized: a compact one (one digit at most) is never
           equal to a non-compact one. */
        if (c->vcompact != (PyUnstable_Long_IsCompact((PyLongObject *)obj) != 0)) {
            return 0;
        }
#endif
        return int_eq_slow(obj, c->value);      /* both big: pure C */
    }
    if (verdict_of(family_of(t), c->vfam) == V_NUM) {
        return PyObject_RichCompareBool(obj, c->value, Py_EQ);  /* pure C */
    }
    return cmp_python(g, bits, acc, items, i);
}

/* Pass-1 inner loop over items [i, end) of the bitmap word starting at base.
   Never calls out (except for ints before 3.12, pure C): it stops at the
   first item whose comparison needs a call -- which might run Python code --
   and returns its index, or end (-1: error).  So what it keeps in registers
   does not have to survive calls.  vkind and mixed are compile-time
   constants at every call site: mixed selects the branch-free family table
   over the one-entry memo for stretches of items of mixed types. */
static ERASE_INLINE Py_ssize_t
scan_fast(PyObject *const *items, Py_ssize_t i, const Py_ssize_t end,
          const Py_ssize_t base, uint64_t *pacc, const vconst *c,
          memo_state *ms, const int vkind, const int mixed)
{
    uint64_t acc = *pacc;
    PyTypeObject *memo_t = ms->t;
    int memo_v = ms->v, misses = ms->misses;
    for (; i < end; i++) {
        PyObject *const obj = items[i];
        PyTypeObject *const t = Py_TYPE(obj);
        if (vkind == K_STR && t == &PyUnicode_Type
#if PY_VERSION_HEX < 0x030C0000
            && PyUnicode_IS_READY(obj)
#endif
            ) {
            if (PyUnicode_GET_LENGTH(obj) != c->vlen ||
                (int)PyUnicode_KIND(obj) != c->vk) {
                continue;
            }
            acc |= (uint64_t)vbuf_eq(&c->vb, PyUnicode_DATA(obj)) << (i - base);
            continue;
        }
        if (vkind == K_INT && t == &PyLong_Type) {
#if PY_VERSION_HEX >= 0x030C0000
            if (c->vcompact && PyUnstable_Long_IsCompact((PyLongObject *)obj)) {
                acc |= (uint64_t)(PyUnstable_Long_CompactValue((PyLongObject *)obj)
                                  == c->vval) << (i - base);
                continue;
            }
            break;                  /* scan_slow() */
#else
            /* No compact-int API: CPython's own int comparison (pure C, no
               Python code, so it can stay in this loop). */
            const int r = int_eq_slow(obj, c->value);
            if (ERASE_UNLIKELY(r < 0)) {
                i = -1;
                break;
            }
            acc |= (uint64_t)r << (i - base);
            continue;
#endif
        }
#if PY_VERSION_HEX >= 0x030C0000
        /* int value vs bool / float item: the exact arithmetic CPython's
           long_richcompare / float_richcompare do for these operands. */
        if (vkind == K_INT && c->vsmall && t == &PyBool_Type &&
            PyUnstable_Long_IsCompact((PyLongObject *)obj)) {
            acc |= (uint64_t)(PyUnstable_Long_CompactValue((PyLongObject *)obj)
                              == c->vval) << (i - base);
            continue;
        }
        if (vkind == K_INT && c->vsmall && t == &PyFloat_Type) {
            acc |= (uint64_t)(PyFloat_AS_DOUBLE(obj) == (double)c->vval) << (i - base);
            continue;
        }
#endif
        if (vkind == K_FLOAT && t == &PyFloat_Type) {
            acc |= (uint64_t)((obj == c->value) |
                              (PyFloat_AS_DOUBLE(obj) == c->vd)) << (i - base);
            continue;
        }
#if PY_VERSION_HEX >= 0x030C0000
        if (vkind == K_FLOAT && t == &PyLong_Type &&
            PyUnstable_Long_IsCompact((PyLongObject *)obj)) {
            const Py_ssize_t x = PyUnstable_Long_CompactValue((PyLongObject *)obj);
            if (XNUM_OK(x)) {
                acc |= (uint64_t)((double)x == c->vd) << (i - base);
                continue;
            }
        }
#endif
        if (vkind == K_BYTES && t == &PyBytes_Type) {
            if (PyBytes_GET_SIZE(obj) != c->vlen) {
                continue;
            }
            acc |= (uint64_t)vbuf_eq(&c->vb, PyBytes_AS_STRING(obj)) << (i - base);
            continue;
        }
        if (obj == c->value) {
            acc |= (uint64_t)1 << (i - base);
            continue;
        }
        /* Another type. */
        int verdict;
        if (!mixed) {
            if (ERASE_LIKELY(t == memo_t)) {
                verdict = memo_v;
            }
            else {
                verdict = verdict_of(family_of(t), c->vfam);
                memo_t = t;
                memo_v = verdict;
                misses++;
            }
        }
        else {
            verdict = verdict_of(famtab_family(c->ft, t), c->vfam);
            misses += (t != memo_t);
            memo_t = t;
            memo_v = verdict;
        }
        if (verdict == V_NEVER) {
            continue;
        }
        break;                      /* needs a call */
    }
    *pacc = acc;
    ms->t = memo_t;
    ms->v = memo_v;
    ms->misses = misses;
    return i;
}

/* Pass 1.  Returns the number of matches, or -1 with an exception set.
   Writes every bitmap word up to where the scan stops.  vkind and vfam are
   compile-time constants at every call site (except vfam for K_GENERIC). */
static ERASE_INLINE Py_ssize_t
scan(PyListObject *self, PyObject *value, const Py_ssize_t n, uint64_t *bits,
     const int vkind, const int vfam, PyObject *module, guard_t *g)
{
    vconst c;
    memset(&c, 0, sizeof(c));
    c.value = value;
    c.vfam = vfam;
    if (vkind == K_STR) {
        c.vlen = PyUnicode_GET_LENGTH(value);
        c.vk = (int)PyUnicode_KIND(value);
        vbuf_init(&c.vb, PyUnicode_DATA(value), (size_t)c.vlen * (size_t)c.vk);
    }
    else if (vkind == K_BYTES) {
        c.vlen = PyBytes_GET_SIZE(value);
        vbuf_init(&c.vb, PyBytes_AS_STRING(value), (size_t)c.vlen);
    }
    else if (vkind == K_FLOAT) {
        c.vd = PyFloat_AS_DOUBLE(value);
    }
#if PY_VERSION_HEX >= 0x030C0000
    else if (vkind == K_INT) {
        c.vcompact = PyUnstable_Long_IsCompact((PyLongObject *)value) != 0;
        if (c.vcompact) {
            c.vval = PyUnstable_Long_CompactValue((PyLongObject *)value);
            c.vsmall = XNUM_OK(c.vval);
        }
    }
#endif
    memo_state ms = {NULL, V_GENERIC, 0};
    int mixed = 0;

    PyObject **items = self->ob_item;
    Py_ssize_t lim = n, count = 0;
    for (Py_ssize_t base = 0; base < lim; base += 64) {
        uint64_t acc = 0;
        Py_ssize_t end = Py_MIN(base + 64, lim);
        Py_ssize_t i = base;
        for (;;) {
            /* Two copies of the loop: one-entry memo for stretches of one
               item type, the family table for stretches of mixed types. */
            i = mixed ? scan_fast(items, i, end, base, &acc, &c, &ms, vkind, 1)
                      : scan_fast(items, i, end, base, &acc, &c, &ms, vkind, 0);
            if (i >= end) {
                break;
            }
            if (ERASE_UNLIKELY(i < 0)) {
                return -1;
            }
            const int eq = scan_slow(g, bits, acc, items, i, &c, vkind);
            if (ERASE_UNLIKELY(eq < 0)) {
                return -1;
            }
            acc |= (uint64_t)eq << (i - base);
            /* Python code may have run: re-read the list. */
            items = self->ob_item;
            lim = Py_MIN(n, Py_SIZE(self));
            end = Py_MIN(base + 64, lim);
            i++;
        }
        bits[(size_t)base >> 6] = acc;
        count += ERASE_POPCOUNT64(acc);

        mixed = ms.misses > MEMO_MAX_MISSES;
        ms.misses = 0;
        if (mixed && c.ft == NULL) {
            const famtab *ft = (const famtab *)PyModule_GetState(module);
            if (ft != NULL && ft->shift != 0) {
                c.ft = ft;
            }
            else {
                mixed = 0;          /* no table: stay with the memo */
            }
        }
    }
    return count;
}

/* Pass 1 for a value whose type is outside the families (a user class, a
   subclass of a builtin, bytes...): every item but the value itself needs
   PyObject_RichCompareBool, so there is nothing to gain from scan_fast(). */
static Py_ssize_t
scan_generic(PyListObject *self, PyObject *value, const Py_ssize_t n,
             uint64_t *bits, guard_t *g)
{
    PyObject **items = self->ob_item;
    Py_ssize_t lim = n, count = 0;
    for (Py_ssize_t base = 0; base < lim; base += 64) {
        uint64_t acc = 0;
        Py_ssize_t end = Py_MIN(base + 64, lim);
        for (Py_ssize_t i = base; i < end; i++) {
            if (items[i] == value) {
                acc |= (uint64_t)1 << (i - base);
                continue;
            }
            const int eq = cmp_python(g, bits, acc, items, i);
            if (ERASE_UNLIKELY(eq < 0)) {
                return -1;
            }
            acc |= (uint64_t)eq << (i - base);
            /* Python code may have run: re-read the list. */
            items = self->ob_item;
            lim = Py_MIN(n, Py_SIZE(self));
            end = Py_MIN(base + 64, lim);
        }
        bits[(size_t)base >> 6] = acc;
        count += ERASE_POPCOUNT64(acc);
    }
    return count;
}

#ifndef Py_GIL_DISABLED
/* After a big deletion give memory back the way list_resize() does: realloc
   when the list fell below half its capacity (not for small allocations,
   like CPython 3.14+), free the buffer when the list is empty (like
   list.clear()).  Free-threaded builds allocate ob_item with a private
   layout: there the next resize shrinks it.  Failure is harmless. */
static void
maybe_shrink(PyListObject *self)
{
    const Py_ssize_t newsize = Py_SIZE(self);
    if (newsize >= (self->allocated >> 1) || self->allocated <= 32) {
        return;
    }
    if (newsize == 0) {
        PyObject **old = self->ob_item;
        self->ob_item = NULL;
        self->allocated = 0;
        PyMem_Free(old);
        return;
    }
    const size_t new_allocated =
        ((size_t)newsize + ((size_t)newsize >> 3) + 6) & ~(size_t)3;
    PyObject **items = (PyObject **)PyMem_Realloc(self->ob_item,
                                                  new_allocated * sizeof(PyObject *));
    if (items == NULL) {
        return;
    }
    self->ob_item = items;
    self->allocated = (Py_ssize_t)new_allocated;
}
#endif

/* Caller holds the list's critical section (free-threaded) or the GIL.
   Returns a new reference to the count, or NULL with an exception set and
   the list unchanged.  The caller releases the guard's references (after
   the critical section). */
static PyObject *
erase_list_lock_held(PyListObject *self, PyObject *value, PyObject *module,
                     guard_t *g)
{
    const Py_ssize_t n = Py_SIZE(self);
    if (n == 0) {
        return PyLong_FromLong(0);
    }

    PyObject *result = NULL;
    uint64_t bits_small[BITS_SMALL];
    PyObject *recycle_small[RECYCLE_SMALL];
    PyObject **recycle = recycle_small;

    const size_t nwords = ((size_t)n + 63) / 64;
    uint64_t *bits = bits_small;
    if (nwords > BITS_SMALL) {
        /* No zeroing needed: pass 1 writes every word it covers. */
        bits = (uint64_t *)PyMem_Malloc(nwords * sizeof(uint64_t));
        if (bits == NULL) {
            return PyErr_NoMemory();
        }
    }

    PyTypeObject *const vtype = Py_TYPE(value);
    int vkind = kind_of(vtype);
#if PY_VERSION_HEX < 0x030C0000
    if (vkind == K_STR && !PyUnicode_IS_READY(value)) {
        vkind = K_GENERIC;
    }
#endif

    Py_ssize_t count;
    /* ---- pass 1: scan (may run Python code) ---- */
    /* The value's family is a constant for the specialised kinds. */
    switch (vkind) {
    case K_STR:
        count = scan(self, value, n, bits, K_STR, FAM_STR, module, g);
        break;
    case K_INT:
        count = scan(self, value, n, bits, K_INT, FAM_NUM, module, g);
        break;
    case K_FLOAT:
        count = scan(self, value, n, bits, K_FLOAT, FAM_NUM, module, g);
        break;
    case K_BYTES:
        count = scan(self, value, n, bits, K_BYTES, FAM_OTHER, module, g);
        break;
    default: {
        const int vfam = family_of(vtype);
        if (vfam == FAM_OTHER) {
            count = scan_generic(self, value, n, bits, g);
        }
        else {
            count = scan(self, value, n, bits, K_GENERIC, vfam, module, g);
        }
        break;
    }
    }
    if (count < 0) {
        goto error;
    }
    if (ERASE_UNLIKELY(Py_SIZE(self) != n)) {
        goto modified;
    }
    if (ERASE_UNLIKELY(g->len != 0) && !guard_verify(g, bits, self->ob_item)) {
        goto modified;
    }
    if (count == 0) {
        result = PyLong_FromLong(0);
        goto done;
    }
    /* The last steps that can fail: after them the list is changed for sure. */
    result = PyLong_FromSsize_t(count);
    if (result == NULL) {
        goto error;
    }
    if (count + 1 > RECYCLE_SMALL) {
        /* +1: the branch-free split below may write one slot past the last
           removed reference. */
        recycle = (PyObject **)PyMem_Malloc(((size_t)count + 1) * sizeof(PyObject *));
        if (recycle == NULL) {
            Py_CLEAR(result);
            PyErr_NoMemory();
            goto error;
        }
    }

    /* ---- pass 2: compact (no Python code runs until the DECREFs) ---- */
    {
        PyObject **const items = self->ob_item;
        size_t w = 0;
        while (bits[w] == 0) {      /* count > 0, so some word is non-zero */
            w++;
        }
#ifndef Py_GIL_DISABLED
        Py_ssize_t j = (Py_ssize_t)w * 64;  /* items before stay where they are */
        Py_ssize_t run = j;                 /* first kept item not yet moved */
        Py_ssize_t r = 0;
        for (; w < nwords; w++) {
            const uint64_t m = bits[w];
            if (m == 0) {
                continue;                   /* whole word kept: the run grows */
            }
            const Py_ssize_t base = (Py_ssize_t)w * 64;
            if (run < base) {
                memmove(&items[j], &items[run], (size_t)(base - run) * sizeof(PyObject *));
                j += base - run;
            }
            if (m == ~(uint64_t)0) {        /* all 64 removed (no bit is set past n) */
                memcpy(&recycle[r], &items[base], 64 * sizeof(PyObject *));
                r += 64;
                run = base + 64;
                continue;
            }
            /* Branch-free: store each item to both destinations and advance
               one of them.  j <= k, so items[j] was already read. */
            const Py_ssize_t end = Py_MIN(base + 64, n);
            Py_ssize_t k = base;
            for (; k + 4 <= end; k += 4) {
                PyObject *const o0 = items[k], *const o1 = items[k + 1];
                PyObject *const o2 = items[k + 2], *const o3 = items[k + 3];
                const uint64_t mb = m >> (k - base);
                const Py_ssize_t b0 = (Py_ssize_t)(mb & 1);
                const Py_ssize_t b1 = (Py_ssize_t)((mb >> 1) & 1);
                const Py_ssize_t b2 = (Py_ssize_t)((mb >> 2) & 1);
                const Py_ssize_t b3 = (Py_ssize_t)((mb >> 3) & 1);
                items[j] = o0;
                recycle[r] = o0;
                j += 1 - b0;
                r += b0;
                items[j] = o1;
                recycle[r] = o1;
                j += 1 - b1;
                r += b1;
                items[j] = o2;
                recycle[r] = o2;
                j += 1 - b2;
                r += b2;
                items[j] = o3;
                recycle[r] = o3;
                j += 1 - b3;
                r += b3;
            }
            for (; k < end; k++) {
                PyObject *const o = items[k];
                const Py_ssize_t bit = (Py_ssize_t)((m >> (k - base)) & 1);
                items[j] = o;
                recycle[r] = o;
                j += 1 - bit;
                r += bit;
            }
            run = end;
        }
        if (run < n) {
            memmove(&items[j], &items[run], (size_t)(n - run) * sizeof(PyObject *));
            j += n - run;
        }
        assert(r == count);
#else
        /* Free-threaded: readers may look at slots concurrently, so publish
           every kept item that moves with a release store. */
        Py_ssize_t j = (Py_ssize_t)w * 64, r = 0;
        for (; w < nwords; w++) {
            uint64_t m = bits[w];
            const Py_ssize_t base = (Py_ssize_t)w * 64;
            const Py_ssize_t end = Py_MIN(base + 64, n);
            for (Py_ssize_t k = base; k < end; k++, m >>= 1) {
                PyObject *const o = items[k];
                if (m & 1) {
                    recycle[r++] = o;
                }
                else {
                    if (j != k) {
                        STORE_SLOT(items[j], o);
                    }
                    j++;
                }
            }
        }
        assert(r == count);
#endif
        assert(j == n - count);
        Py_SET_SIZE(self, j);
    }
#ifndef Py_GIL_DISABLED
    maybe_shrink(self);
#endif
    if (bits != bits_small) {
        PyMem_Free(bits);
        bits = bits_small;
    }

    /* The list is consistent again; now drop the references the list held
       (the caller then drops the guard's).  __del__ may run from here on. */
    for (Py_ssize_t r = count - 1; r >= 0; r--) {
        Py_DECREF(recycle[r]);
    }
    if (recycle != recycle_small) {
        PyMem_Free(recycle);
    }
    goto done;

modified:
    PyErr_SetString(PyExc_RuntimeError, "list modified during erase()");
error:
    assert(result == NULL);
done:
    if (bits != bits_small) {
        PyMem_Free(bits);
    }
    return result;
}

static PyObject *
erase_list(PyObject *seq, PyObject *value, PyObject *module)
{
    PyObject *result;
    guard_t g;
    guard_init(&g, seq, value, module);
#ifdef Py_GIL_DISABLED
    /* The critical section lives in the list: keep it alive until it ends
       (the arguments may be borrowed from a container that code run by a
       comparison or a __del__ clears, e.g. a functools.partial). */
    Py_INCREF(seq);
    Py_INCREF(value);
#endif
    Py_BEGIN_CRITICAL_SECTION(seq);
    result = erase_list_lock_held((PyListObject *)seq, value, module, &g);
    Py_END_CRITICAL_SECTION();
    if (ERASE_UNLIKELY(g.buf != NULL)) {
        guard_release(&g);
    }
#ifdef Py_GIL_DISABLED
    Py_DECREF(value);
    Py_DECREF(seq);
#endif
    return result;
}

/* Anything but a list (or a list subclass that keeps list's item
   assignment): erase._pure._erase_generic(seq, value). */
static PyObject *
erase_generic(PyObject *seq, PyObject *value)
{
    PyObject *result = NULL;
    /* Importing and calling run Python code: own the arguments. */
    Py_INCREF(seq);
    Py_INCREF(value);
    PyObject *mod = PyImport_ImportModule("erase._pure");
    if (mod != NULL) {
        PyObject *func = PyObject_GetAttrString(mod, "_erase_generic");
        Py_DECREF(mod);
        if (func != NULL) {
            PyObject *args[2];
            args[0] = seq;
            args[1] = value;
            result = PyObject_Vectorcall(func, args, 2, NULL);
            Py_DECREF(func);
        }
    }
    Py_DECREF(value);
    Py_DECREF(seq);
    return result;
}

static inline int
is_plain_list(PyObject *seq)
{
    if (ERASE_LIKELY(PyList_CheckExact(seq))) {
        return 1;
    }
    if (!PyList_Check(seq)) {
        return 0;
    }
    /* A subclass that keeps list's item/slice assignment and deletion (no
       __setitem__ / __delitem__ of its own).  CPython gives every class
       statement subclass of list the generic sq_ass_item dispatcher (it
       calls whatever __setitem__ / __delitem__ resolve to -- list's, when
       mp_ass_subscript is list's), so sq_ass_item must be list's own only
       for static types. */
    PyTypeObject *const t = Py_TYPE(seq);
    return t->tp_as_mapping != NULL && t->tp_as_sequence != NULL &&
           t->tp_as_mapping->mp_ass_subscript ==
               PyList_Type.tp_as_mapping->mp_ass_subscript &&
           (t->tp_as_sequence->sq_ass_item ==
                PyList_Type.tp_as_sequence->sq_ass_item ||
            (t->tp_flags & Py_TPFLAGS_HEAPTYPE) != 0);
}

PyDoc_STRVAR(erase__doc__,
"erase($module, seq, value, /)\n"
"--\n"
"\n"
"Remove every occurrence of value from seq, in place; return how many were removed.\n"
"\n"
"An item x is removed when `x is value or x == value` -- the test\n"
"list.remove() and list.count() use, with the item on the left -- and each\n"
"item is compared exactly once, in order.  Returns 0 if value does not\n"
"occur.  If a comparison raises, the exception propagates and seq is left\n"
"unchanged; if seq is modified while the comparisons run, RuntimeError is\n"
"raised and seq is left as that modification made it.");

static PyObject *
erase_erase(PyObject *module, PyObject *const *args, Py_ssize_t nargs)
{
    if (ERASE_UNLIKELY(nargs != 2)) {
        PyErr_Format(PyExc_TypeError,
                     "erase() takes exactly 2 arguments (%zd given)", nargs);
        return NULL;
    }
    if (ERASE_LIKELY(is_plain_list(args[0]))) {
        return erase_list(args[0], args[1], module);
    }
    return erase_generic(args[0], args[1]);
}

static int
erase_exec(PyObject *module)
{
    famtab *ft = (famtab *)PyModule_GetState(module);
    if (ft == NULL) {
        return -1;
    }
    famtab_init(ft);
    return 0;
}

static PyMethodDef erase_methods[] = {
    {"erase", (PyCFunction)(void (*)(void))erase_erase, METH_FASTCALL,
     erase__doc__},
    {NULL, NULL, 0, NULL},
};

static PyModuleDef_Slot erase_slots[] = {
    {Py_mod_exec, erase_exec},
#if PY_VERSION_HEX >= 0x030C0000
    {Py_mod_multiple_interpreters, Py_MOD_PER_INTERPRETER_GIL_SUPPORTED},
#endif
#if PY_VERSION_HEX >= 0x030D0000
    {Py_mod_gil, Py_MOD_GIL_NOT_USED},
#endif
    {0, NULL},
};

static struct PyModuleDef erase_module = {
    PyModuleDef_HEAD_INIT,
    .m_name = "erase._erase",
    .m_doc = "C implementation of erase.erase().",
    .m_size = sizeof(famtab),
    .m_methods = erase_methods,
    .m_slots = erase_slots,
};

PyMODINIT_FUNC PyInit__erase(void);   /* (-Wmissing-prototypes) */

PyMODINIT_FUNC
PyInit__erase(void)
{
    return PyModuleDef_Init(&erase_module);
}
