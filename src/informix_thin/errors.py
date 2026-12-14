"""PEP 249 exceptions and the mapping from Informix error codes to them."""

from __future__ import annotations

__all__ = [
    "Warning",
    "Error",
    "InterfaceError",
    "DatabaseError",
    "DataError",
    "OperationalError",
    "IntegrityError",
    "InternalError",
    "ProgrammingError",
    "NotSupportedError",
    "ProtocolError",
    "QueryTimeoutError",
    "LoadError",
]


class Warning(Exception):
    """Important warnings (PEP 249). The driver does not raise it."""


class Error(Exception):
    """Base class of all driver errors.

    ``sqlcode`` and ``isamcode`` are the Informix codes (0 when the error did not come from
    the server), ``offset`` is the position in the SQL text the server pointed at, and
    ``connection_unusable`` says that the connection was closed because of this error.
    """

    #: For executemany: the index of the row that failed.
    row_index: int | None = None

    def __init__(
        self,
        message: str,
        sqlcode: int = 0,
        isamcode: int = 0,
        offset: int | None = None,
        sqlstate: str | None = None,
        connection_unusable: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.sqlcode = sqlcode
        self.isamcode = isamcode
        self.offset = offset
        self.sqlstate = sqlstate
        self.connection_unusable = connection_unusable

    def __reduce__(self):
        # Keep the extra attributes across pickle (multiprocessing).
        return (
            type(self),
            (
                self.message,
                self.sqlcode,
                self.isamcode,
                self.offset,
                self.sqlstate,
                self.connection_unusable,
            ),
            self.__dict__,
        )


class InterfaceError(Error):
    """Misuse of the driver itself, for example using a closed connection."""


class DatabaseError(Error):
    """An error reported by, or about, the database."""


class DataError(DatabaseError):
    """A value cannot be converted, is out of range, or does not fit."""


class OperationalError(DatabaseError):
    """Lost connections, failed logins, locks, timeouts."""


class IntegrityError(DatabaseError):
    """A constraint or unique index was violated."""


class InternalError(DatabaseError):
    """The database or the protocol is in an unexpected state."""


class ProgrammingError(DatabaseError):
    """Wrong SQL, wrong parameters, wrong order of calls."""


class NotSupportedError(DatabaseError):
    """The server or the driver does not support the request."""


class ProtocolError(InternalError):
    """The server sent something the driver does not understand. The connection is closed."""


class QueryTimeoutError(OperationalError):
    """The statement did not finish within the time limit."""


class LoadError(DatabaseError):
    """:meth:`Connection.load` failed. The original error is the ``__cause__``; its
    ``sqlcode`` and ``isamcode`` are repeated here."""

    #: The 1-based number of the record that failed; the server accepted every record before
    #: it. 0 when the error is not about one record: a missing or locked table, a lost
    #: connection. Records are counted, not lines, and empty lines are skipped.
    row: int = 0
    #: The column whose field could not be converted; ``None`` for an error of the server.
    column: str | None = None
    #: The text of that field. It is data, so it is not part of the message.
    text: str | None = None


_CLASSES: dict[type[Error], tuple[int, ...]] = {
    IntegrityError: (-100, -239, -268, -371, -391, -530, -691, -692, -703),
    DataError: (
        -1201,
        -1202,
        -1204,
        -1205,
        -1206,
        -1209,
        -1210,
        -1212,
        -1213,
        -1214,
        -1215,
        -1218,
        -1226,
        -1227,
        -1228,
        -1260,
        -1261,
        -1262,
        -1263,
        -1264,
        -1265,
        -1266,
        -1267,
        -1268,
        -1277,
        -1279,
        -1301,
        -1302,
        -1303,
        -1304,
    ),
    ProgrammingError: (
        -201,
        -202,
        -203,
        -205,
        -206,
        -217,
        -219,
        -227,
        -235,
        -236,
        -249,
        -254,
        -255,
        -259,
        -261,
        -267,
        -272,
        -273,
        -274,
        -275,
        -284,
        -285,
        -290,
        -293,
        -294,
        -297,
        -298,
        -309,
        -310,
        -316,
        -319,
        -350,
        -387,
        -535,
        -674,
        -686,
        -9628,
        -9700,
        -9717,
    ),
    OperationalError: (
        -107,
        -113,
        -134,
        -143,
        -144,
        -154,
        -213,
        -233,
        -242,
        -243,
        -244,
        -245,
        -252,
        -263,
        -271,
        -288,
        -289,
        -329,
        -349,
        -378,
        -406,
        -425,
        -440,
        -458,
        -468,
        -908,
        -930,
        -931,
        -951,
        -952,
        -956,
        -1803,
        -1809,
        -12209,
        -25555,
        -25580,
        -25582,
        -27001,
        -27002,
        -79716,
        -79879,
        -79885,
    ),
    NotSupportedError: (-256, -311, -460),
}

_BY_CODE: dict[int, type[Error]] = {code: cls for cls, codes in _CLASSES.items() for code in codes}

# ISAM codes that decide the class when the SQL code is a generic one ("could not read row").
_BY_ISAM: dict[int, type[Error]] = {
    -100: IntegrityError,
    -107: OperationalError,
    -113: OperationalError,
    -134: OperationalError,
    -143: OperationalError,
    -144: OperationalError,
    -154: OperationalError,
}

# The server sends only the variable part of most messages (usually a name); these are
# the texts that belong around it.
_TEXTS: dict[int, str] = {
    -201: "A syntax error has occurred.",
    -202: "An illegal character has been found in the statement.",
    -206: "The specified table (%s) is not in the database.",
    -217: "Column (%s) not found in any table in the query (or SLV is undefined).",
    -233: "Cannot read record that is locked by another user.",
    -236: "Number of columns in INSERT does not match number of VALUES.",
    -239: "Could not insert new row - duplicate value in a UNIQUE INDEX column.",
    -242: "Could not open database table (%s).",
    -243: "Could not position within a table (%s).",
    -244: "Could not do a physical-order read to fetch next row.",
    -245: "Could not position within a file via an index.",
    -255: "Not in transaction.",
    -256: "Transaction not available.",
    -268: "Unique constraint (%s) violated.",
    -271: "Could not insert new row into the table.",
    -284: "A subquery has returned not exactly one row.",
    -310: "Table (%s) already exists in database.",
    -316: "Index (%s) already exists in database.",
    -329: "Database not found or no system permission.",
    -349: "Database not selected yet.",
    -378: "Record currently locked by another user.",
    -387: "No connect permission.",
    -391: "Cannot insert a null into column (%s).",
    -458: "Long transaction aborted.",
    -530: "Check constraint (%s) failed.",
    -535: "Already in transaction.",
    -674: "Routine (%s) can not be resolved.",
    -691: "Missing key in referenced table for referential constraint (%s).",
    -692: "Key value for constraint (%s) is still being referenced.",
    -703: "Primary key on table (%s) has a field with a null key value.",
    -908: "Attempt to connect to database server (%s) failed.",
    -930: "Cannot connect to database server (%s).",
    -951: "Incorrect password or user is not known on the database server.",
    -952: "User's password is not correct for the database server.",
    -759: "Cannot use database commands in an explicit database connection.",
    -1202: "An attempt was made to divide by zero.",
    -1205: "Invalid month in date.",
    -1213: "A character to numeric conversion process failed.",
    -1226: "Decimal or money value exceeds maximum precision.",
    -1279: "Value exceeds string column length.",
    -1809: "Server rejected the connection.",
    -23197: "Database locale information mismatch.",
}

_ISAM_TEXTS: dict[int, str] = {
    -100: "duplicate value for a record with unique key",
    -107: "record is locked",
    -111: "no record found",
    -113: "the file is locked",
    -134: "no more locks",
    -143: "deadlock detected",
    -144: "key value locked",
    -154: "lock timeout expired",
}


def server_error(
    sqlcode: int,
    isamcode: int = 0,
    detail: str = "",
    offset: int | None = None,
    sqlstate: str | None = None,
) -> Error:
    """Build the exception for an error reported by the server."""
    text = _TEXTS.get(sqlcode)
    if text is None:
        text = detail or f"Informix error {sqlcode}."
    elif "%s" in text:
        if detail:
            text = text.replace("%s", detail)
        else:
            text = text.replace(" (%s)", "").replace("%s", "?")
    elif detail and detail not in text:
        text = f"{text} ({detail})"
    codes = f"SQL {sqlcode}" if not isamcode else f"SQL {sqlcode}, ISAM {isamcode}"
    message = f"[{codes}] {text}"
    if isamcode in _ISAM_TEXTS:
        message += f" ({_ISAM_TEXTS[isamcode]})"
    cls = _BY_CODE.get(sqlcode)
    if cls is None or sqlcode in (-242, -243, -244, -245, -271):
        cls = _BY_ISAM.get(isamcode, cls or DatabaseError)
    return cls(message, sqlcode, isamcode, offset, sqlstate)
