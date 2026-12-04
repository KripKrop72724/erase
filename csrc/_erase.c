/*
 * _erase.c -- STAND-IN (prototype v3) used only for the first CI dry run
 *
 *   remove_all(lst, value, /) -> int
 *
 * Remove every occurrence of `value` from the list `lst`, in place, and return
 * how many items were removed (0 if none; it never raises "not found").
 *
 * Semantics: item x is removed iff `x is value or x == value`, evaluated as
 * PyObject_RichCompareBool(x, value, Py_EQ) -- the exact test list.remove(),
 * list.count() and `in` use, with the list item on the left as they do.  So the
 * result is what you get by calling lst.remove(value) until it raises, and the
 * return value equals lst.count(value) taken before the call.
 *
 * Algorithm: O(n) comparisons, no temporary list; kept items are never
 * INCREF'd/DECREF'd (they only slide down).
 *
 *   Pass 1 (scan): compare every item; record matches in a bitmap and the
 *     matched objects in a buffer.  This is the only phase that can run Python
 *     code (__eq__).  The list is untouched and fully valid while it runs, so
 *     an __eq__ that reads the list sees it normally.  If a comparison raises,
 *     the list is left unchanged.
 *   Guard: if Python code ran during the scan, the list may have been changed
 *     by it (or by another thread meanwhile).  From the moment the first such
 *     comparison starts we hold strong references to every matched object, and
 *     before touching the list we check that its size is unchanged and that
 *     every slot we are about to clear still holds the very object that
 *     compared equal.  Otherwise: RuntimeError, list unchanged.  So we can
 *     never remove an item that was not compared equal (CPython's own
 *     list.remove can, on free-threaded builds: gh-148259).
 *   Pass 2 (compact): pure pointer moves, no Python code: kept items slide
 *     down, the size is updated (and, on GIL builds, a mostly-empty buffer is
 *     shrunk like list_resize() would), and only then are the removed
 *     references released -- their __del__ may run arbitrary code and must see
 *     a consistent list.  Same order of operations as CPython's list_ass_slice.
 *
 * Equality fast paths (no Python code can run, so no INCREF/DECREF needed):
 *   - identity first, like CPython;
 *   - same exact type str / int / float / bytes: compared directly in C;
 *   - exact builtin types of different "families" (str / numbers / None /
 *     tuple / list / dict) are never equal, so e.g. removing None from a list
 *     of str and int never calls a comparison at all;
 *   - exact numbers of different types (int vs float ...): CPython's own
 *     comparison, which is pure C.
 * Everything else goes through PyObject_RichCompareBool with the item
 * INCREF'd around the call, exactly as list.count() does.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <string.h>

#if PY_VERSION_HEX < 0x030D0000
/* Before 3.13 there are no critical sections; the GIL serialises us. */
#  define Py_BEGIN_CRITICAL_SECTION(op) {
#  define Py_END_CRITICAL_SECTION() }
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
#  define UNLIKELY(x) __builtin_expect(!!(x), 0)
#else
#  define UNLIKELY(x) (x)
#endif

#define BITS_SMALL 32      /* bitmap words on the stack: lists up to 2048 items */
#define MATCHED_SMALL 16   /* matched objects held on the stack */

#define BIT_IS_SET(bits, i) (((bits)[(size_t)(i) >> 6] >> ((size_t)(i) & 63)) & 1)

enum { K_GENERIC = 0, K_STR, K_INT, K_FLOAT, K_BYTES };
enum { FAM_OTHER = 0, FAM_STR, FAM_NUM, FAM_NONE, FAM_TUPLE, FAM_LIST, FAM_DICT };

/* Exact builtin types whose == against a type of another family is always
   False, decided in C with no Python code, no warnings and no errors.
   bytes/bytearray are deliberately absent: comparing them with str or int
   emits BytesWarning under -b. */
static inline int
family_of(PyTypeObject *t, PyTypeObject *none_type)
{
    if (t == &PyUnicode_Type) return FAM_STR;
    if (t == &PyLong_Type || t == &PyFloat_Type ||
        t == &PyBool_Type || t == &PyComplex_Type) return FAM_NUM;
    if (t == none_type) return FAM_NONE;
    if (t == &PyTuple_Type) return FAM_TUPLE;
    if (t == &PyList_Type) return FAM_LIST;
    if (t == &PyDict_Type) return FAM_DICT;
    return FAM_OTHER;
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

/* Both exact str (and, before 3.12, both "ready"). Same as CPython's unicode_eq. */
static inline int
str_eq(PyObject *a, PyObject *b)
{
    Py_ssize_t len = PyUnicode_GET_LENGTH(a);
    if (PyUnicode_GET_LENGTH(b) != len) return 0;
    int kind = (int)PyUnicode_KIND(a);
    if ((int)PyUnicode_KIND(b) != kind) return 0;
    return memcmp(PyUnicode_DATA(a), PyUnicode_DATA(b),
                  (size_t)len * (size_t)kind) == 0;
}

/* Both exact int. 1/0, or -1 with an exception set (not expected). */
static inline int
int_eq(PyObject *a, PyObject *b)
{
#if PY_VERSION_HEX >= 0x030C0000
    if (PyUnstable_Long_IsCompact((PyLongObject *)a) &&
        PyUnstable_Long_IsCompact((PyLongObject *)b)) {
        return PyUnstable_Long_CompactValue((PyLongObject *)a) ==
               PyUnstable_Long_CompactValue((PyLongObject *)b);
    }
#endif
    PyObject *res = PyLong_Type.tp_richcompare(a, b, Py_EQ);
    if (res == NULL) return -1;
    int r = (res == Py_True);
    Py_DECREF(res);
    return r;
}

/* Both exact bytes. */
static inline int
bytes_eq(PyObject *a, PyObject *b)
{
    Py_ssize_t len = PyBytes_GET_SIZE(a);
    return PyBytes_GET_SIZE(b) == len &&
           memcmp(PyBytes_AS_STRING(a), PyBytes_AS_STRING(b), (size_t)len) == 0;
}

/* Double the matched-objects buffer (never beyond `limit` entries). */
static int
grow_buffer(PyObject ***buf, Py_ssize_t *cap, PyObject **small, Py_ssize_t limit)
{
    Py_ssize_t newcap = *cap * 2;
    if (newcap > limit) newcap = limit;
    PyObject **nb;
    if (*buf == small) {
        nb = (PyObject **)PyMem_Malloc((size_t)newcap * sizeof(PyObject *));
        if (nb != NULL) memcpy(nb, small, (size_t)*cap * sizeof(PyObject *));
    }
    else {
        nb = (PyObject **)PyMem_Realloc(*buf, (size_t)newcap * sizeof(PyObject *));
    }
    if (nb == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    *buf = nb;
    *cap = newcap;
    return 0;
}

#ifndef Py_GIL_DISABLED
/* After a big deletion give memory back the way list_resize() does: realloc
   when the list fell below half its capacity.  (GIL builds allocate ob_item
   with PyMem_*; free-threaded builds use a private array layout, so there we
   keep the capacity -- the next resize will shrink it.)  Failure is harmless. */
static void
maybe_shrink(PyListObject *self)
{
    const Py_ssize_t newsize = Py_SIZE(self);
    if (newsize >= (self->allocated >> 1) || self->allocated <= 32) return;
    if (newsize == 0) {                     /* like list.clear() */
        PyObject **old = self->ob_item;
        self->ob_item = NULL;
        self->allocated = 0;
        PyMem_Free(old);
        return;
    }
    size_t new_allocated = ((size_t)newsize + ((size_t)newsize >> 3) + 6) & ~(size_t)3;
    PyObject **items = (PyObject **)PyMem_Realloc(self->ob_item,
                                                  new_allocated * sizeof(PyObject *));
    if (items == NULL) return;
    self->ob_item = items;
    self->allocated = (Py_ssize_t)new_allocated;
}
#endif

/* Caller holds the list's critical section (free-threaded) or the GIL.
   Returns a new reference to the count, or NULL with an exception set and
   the list unchanged. */
static PyObject *
remove_all_lock_held(PyListObject *self, PyObject *value)
{
    const Py_ssize_t n = Py_SIZE(self);
    if (n == 0) {
        return PyLong_FromLong(0);
    }
    PyObject *result = NULL;

    uint64_t bits_small[BITS_SMALL];
    PyObject *matched_small[MATCHED_SMALL];
    PyObject **matched = matched_small;     /* objects that compared equal */
    Py_ssize_t mcap = MATCHED_SMALL;
    const size_t nwords = ((size_t)n + 63) / 64;
    uint64_t *bits = bits_small;            /* bit i set <=> item i is removed */
    if (nwords <= BITS_SMALL) {
        memset(bits_small, 0, nwords * sizeof(uint64_t));
    }
    else {
        bits = (uint64_t *)PyMem_Calloc(nwords, sizeof(uint64_t));
        if (bits == NULL) {
            return PyErr_NoMemory();
        }
    }

    PyTypeObject *const vtype = Py_TYPE(value);
    PyTypeObject *const none_type = Py_TYPE(Py_None);
    int vkind = kind_of(vtype);
#if PY_VERSION_HEX < 0x030C0000
    if (vkind == K_STR && !PyUnicode_IS_READY(value)) {
        vkind = K_GENERIC;
    }
#endif
    const int vfam = family_of(vtype, none_type);

    Py_ssize_t count = 0, first = -1, i, r;
    /* Set once a comparison may have run Python code.  From then on every
       entry of `matched` is a strong reference we own. */
    int ran_python = 0;

    /* ---- pass 1: scan (may run Python code) ---- */
    for (i = 0; i < n && i < Py_SIZE(self); i++) {
        PyObject *const obj = self->ob_item[i];
        int eq, owned = 0;
        if (obj == value) {
            eq = 1;
        }
        else {
            PyTypeObject *const t = Py_TYPE(obj);
            if (t == vtype && vkind != K_GENERIC
#if PY_VERSION_HEX < 0x030C0000
                && (vkind != K_STR || PyUnicode_IS_READY(obj))
#endif
                ) {
                switch (vkind) {
                case K_STR:
                    eq = str_eq(obj, value);
                    break;
                case K_INT:
                    eq = int_eq(obj, value);
                    if (eq < 0) goto error;
                    break;
                case K_FLOAT:
                    eq = PyFloat_AS_DOUBLE(obj) == PyFloat_AS_DOUBLE(value);
                    break;
                default: /* K_BYTES */
                    eq = bytes_eq(obj, value);
                    break;
                }
            }
            else {
                const int ofam = vfam ? family_of(t, none_type) : FAM_OTHER;
                if (ofam != FAM_OTHER && ofam != vfam) {
                    eq = 0;                     /* e.g. None vs str, str vs int */
                }
                else if (ofam == FAM_NUM) {     /* both exact numbers: pure C */
                    eq = PyObject_RichCompareBool(obj, value, Py_EQ);
                    if (eq < 0) goto error;
                }
                else {                          /* may run arbitrary Python code */
                    if (!ran_python) {
                        /* The list may change from now on: own every match so far
                           (still alive: nothing has run that could free them). */
                        for (r = 0; r < count; r++) {
                            Py_INCREF(matched[r]);
                        }
                        ran_python = 1;
                    }
                    Py_INCREF(obj);
                    eq = PyObject_RichCompareBool(obj, value, Py_EQ);
                    if (eq > 0) {
                        owned = 1;              /* keep this reference in matched[] */
                    }
                    else {
                        Py_DECREF(obj);
                        if (eq < 0) goto error;
                    }
                }
            }
        }
        if (eq) {
            if (UNLIKELY(count == mcap) &&
                grow_buffer(&matched, &mcap, matched_small, n) < 0) {
                if (owned) Py_DECREF(obj);
                goto error;
            }
            if (ran_python && !owned) {
                Py_INCREF(obj);                 /* fast path match after Python ran */
            }
            matched[count++] = obj;
            bits[(size_t)i >> 6] |= (uint64_t)1 << ((size_t)i & 63);
            if (first < 0) first = i;
        }
    }

    if (UNLIKELY(Py_SIZE(self) != n)) {
        goto modified;
    }
    if (count == 0) {
        if (bits != bits_small) PyMem_Free(bits);
        return PyLong_FromLong(0);
    }

    PyObject **const items = self->ob_item;
    if (ran_python) {
        /* Every slot we are about to clear must still hold the object that
           compared equal (we own a reference, so the address can't be reused). */
        for (i = first, r = 0; i < n && r < count; i++) {
            if (BIT_IS_SET(bits, i)) {
                if (UNLIKELY(items[i] != matched[r])) {
                    goto modified;
                }
                r++;
            }
        }
    }

    /* Last step that can fail: after this the list is changed for sure. */
    result = PyLong_FromSsize_t(count);
    if (result == NULL) {
        goto error;
    }

    /* ---- pass 2: compact (no Python code runs until the DECREFs) ---- */
    {
        Py_ssize_t j = first;
        for (i = first; i < n; i++) {
            if (!BIT_IS_SET(bits, i)) {
                STORE_SLOT(items[j], items[i]);
                j++;
            }
        }
        Py_SET_SIZE(self, j);
    }
#ifndef Py_GIL_DISABLED
    maybe_shrink(self);
#endif
    if (bits != bits_small) PyMem_Free(bits);

    /* The list is consistent again; now drop the references the list held
       (and, if Python ran, ours too).  __del__ may run from here on. */
    for (r = count - 1; r >= 0; r--) {
        if (ran_python) {
            Py_DECREF(matched[r]);              /* cannot be the last reference */
        }
        Py_DECREF(matched[r]);
    }
    if (matched != matched_small) PyMem_Free(matched);
    return result;

modified:
    PyErr_SetString(PyExc_RuntimeError, "list modified during erase()");
error:
    if (bits != bits_small) PyMem_Free(bits);
    if (ran_python) {
        for (r = count - 1; r >= 0; r--) {
            Py_DECREF(matched[r]);
        }
    }
    if (matched != matched_small) PyMem_Free(matched);
    return NULL;
}

PyDoc_STRVAR(remove_all__doc__,
"erase($module, seq, value, /)\n"
"--\n"
"\n"
"Remove every occurrence of value from lst, in place; return how many were removed.\n"
"\n"
"An item x is removed when `x is value or x == value` -- the test list.remove()\n"
"and list.count() use -- and each item is compared exactly once. The result\n"
"equals lst[:] = [x for x in lst if not (x is value or x == value)], done in\n"
"place without a temporary list. If a comparison raises, or the list is\n"
"modified while comparisons run (RuntimeError), lst is left unchanged.");

static PyObject *
remove_all(PyObject *Py_UNUSED(module), PyObject *const *args, Py_ssize_t nargs)
{
    if (nargs != 2) {
        PyErr_Format(PyExc_TypeError,
                     "erase() takes exactly 2 arguments (%zd given)", nargs);
        return NULL;
    }
    PyObject *lst = args[0], *value = args[1];
    PyTypeObject *tp = Py_TYPE(lst);
    if (!(tp == &PyList_Type ||
          (PyList_Check(lst) &&
           tp->tp_as_mapping && tp->tp_as_mapping->mp_ass_subscript == PyList_Type.tp_as_mapping->mp_ass_subscript &&
           tp->tp_as_sequence && tp->tp_as_sequence->sq_ass_item == PyList_Type.tp_as_sequence->sq_ass_item))) {
        PyObject *mod = PyImport_ImportModule("erase._pure");
        if (mod == NULL) return NULL;
        PyObject *res = PyObject_CallMethod(mod, "_erase_generic", "OO", lst, value);
        Py_DECREF(mod);
        return res;
    }
    PyObject *result;
    /* Arguments may be borrowed from a container that __eq__ code can clear
       (e.g. functools.partial): keep both alive until we are done. */
    Py_INCREF(lst);
    Py_INCREF(value);
    Py_BEGIN_CRITICAL_SECTION(lst);
    result = remove_all_lock_held((PyListObject *)lst, value);
    Py_END_CRITICAL_SECTION();
    Py_DECREF(value);
    Py_DECREF(lst);
    return result;
}

static PyMethodDef removeall_methods[] = {
    {"erase", (PyCFunction)(void (*)(void))remove_all, METH_FASTCALL,
     remove_all__doc__},
    {NULL, NULL, 0, NULL},
};

static PyModuleDef_Slot removeall_slots[] = {
#if PY_VERSION_HEX >= 0x030C0000
    {Py_mod_multiple_interpreters, Py_MOD_PER_INTERPRETER_GIL_SUPPORTED},
#endif
#if PY_VERSION_HEX >= 0x030D0000
    {Py_mod_gil, Py_MOD_GIL_NOT_USED},
#endif
    {0, NULL},
};

static struct PyModuleDef removeall_module = {
    PyModuleDef_HEAD_INIT,
    .m_name = "erase._erase",
    .m_doc = "Prototype: remove every occurrence of a value from a list, in place.",
    .m_size = 0,
    .m_methods = removeall_methods,
    .m_slots = removeall_slots,
};

PyMODINIT_FUNC
PyInit__erase(void)
{
    return PyModuleDef_Init(&removeall_module);
}
