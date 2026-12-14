# C types for rows.py, used only when it is compiled.
cimport cython

cdef bint _COMPILED


@cython.locals(
    p=cython.p_uchar,
    kind=int,
    start=Py_ssize_t,
    width=Py_ssize_t,
    size=Py_ssize_t,
    pos=Py_ssize_t,
    off=Py_ssize_t,
    length=Py_ssize_t,
    end=Py_ssize_t,
    count=Py_ssize_t,
    number=int,
    latin=bint,
    row=list,
)
cpdef list decode_row(bytes data, list plan, bint walk, encoding, bint trim, bint varlen)


@cython.locals(
    p=cython.p_uchar,
    data=bytes,
    head_size=Py_ssize_t,
    end=Py_ssize_t,
    here=Py_ssize_t,
    start=Py_ssize_t,
    stop=Py_ssize_t,
    size=Py_ssize_t,
)
cpdef Py_ssize_t decode_tuples(
    bytearray buf, Py_ssize_t pos, list plan, bint walk, encoding, bint trim, bint varlen, bint large,
    list rows, list errors
)
