"""Which company the code is working for right now (stage 5).

A context variable, like the usage scope of stage 4: set once at the edge (the console
command, the API, the worker for each job) and read deep inside, without passing it
through every function. Two places read it:
- db.py, when a transaction starts: tells PostgreSQL the company, and Row-Level Security
  then hides every row of the other companies;
- db.py, when a row is created: stamps it with the company.
"""

from contextvars import ContextVar

_company_id: ContextVar[int | None] = ContextVar("company_id", default=None)


class NoCompanyError(RuntimeError):
    pass


def current_company_id() -> int | None:
    return _company_id.get()


def require_company_id() -> int:
    company_id = _company_id.get()
    if company_id is None:
        raise NoCompanyError("No hay empresa activa: los datos de una empresa solo se escriben dentro de su contexto")
    return company_id


def set_company_id(company_id: int | None):
    """Returns a token for reset_company_id (use app.companies.working_for instead)."""
    return _company_id.set(company_id)


def reset_company_id(token) -> None:
    _company_id.reset(token)
