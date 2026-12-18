"""libpq helpers shared by the app and the tests."""
import configparser
import os

from psycopg.conninfo import conninfo_to_dict, make_conninfo


def inline_service(dsn: str) -> str:
    """Expand ``service=NAME`` from ~/.pg_service.conf into explicit parameters.

    psycopg only fails over across hosts it can see itself: with a host list hidden inside a
    libpq service file it keeps retrying the first host. agent_db is a Patroni cluster, so the
    service is expanded before connecting.
    """
    params = conninfo_to_dict(dsn)
    name = params.pop("service", None)
    if not name:
        return dsn
    parser = configparser.ConfigParser(interpolation=None)
    parser.read([os.environ.get("PGSERVICEFILE", os.path.expanduser("~/.pg_service.conf"))])
    if not parser.has_section(name):
        return dsn
    merged = dict(parser[name])
    merged.update(params)
    return make_conninfo("", **merged)
