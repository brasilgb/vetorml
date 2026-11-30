"""Administração de aplicações e credenciais. Roda com a credencial de migração (dona das tabelas).

Uso: python -m vetorml.cli <comando> ...
"""

from __future__ import annotations

import argparse
import re
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from vetorml.config import Settings
from vetorml.db import build_engine
from vetorml.models import ApiClient, Application, ClientTenantGrant
from vetorml.security import generate_token, hash_token

_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_TENANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _session() -> Session:
    return Session(build_engine(Settings()))


def cmd_add_application(args: argparse.Namespace) -> None:
    if not _SLUG.match(args.slug):
        sys.exit("slug inválido")
    with _session() as s, s.begin():
        if s.get(Application, args.slug) is None:
            s.add(Application(slug=args.slug, name=args.name))
    print(f"aplicação {args.slug} ok")


def cmd_create_client(args: argparse.Namespace) -> None:
    bad = [t for t in args.tenant if not _TENANT.match(t)]
    if bad:
        sys.exit(f"tenant inválido: {bad}")
    token = generate_token()
    with _session() as s, s.begin():
        if s.get(Application, args.application) is None:
            sys.exit(f"aplicação {args.application} não existe")
        client = ApiClient(name=args.name, application_slug=args.application, token_hash=hash_token(token))
        client.tenants = [ClientTenantGrant(tenant_id=t) for t in sorted(set(args.tenant))]
        s.add(client)
    # O token só aparece aqui, uma vez, e vai para stdout para ser redirecionado a um arquivo protegido.
    print(token)


def cmd_list_clients(_: argparse.Namespace) -> None:
    with _session() as s:
        for c in s.scalars(select(ApiClient).order_by(ApiClient.id)):
            tenants = ",".join(sorted(g.tenant_id for g in c.tenants))
            print(f"{c.id}\t{c.name}\t{c.application_slug}\t{'ativo' if c.active else 'inativo'}\t{tenants}")


def cmd_disable_client(args: argparse.Namespace) -> None:
    with _session() as s, s.begin():
        client = s.scalar(select(ApiClient).where(ApiClient.name == args.name))
        if client is None:
            sys.exit("credencial não encontrada")
        client.active = False
    print(f"{args.name} desativada")


def cmd_delete_client(args: argparse.Namespace) -> None:
    with _session() as s, s.begin():
        client = s.scalar(select(ApiClient).where(ApiClient.name == args.name))
        if client is None:
            sys.exit("credencial não encontrada")
        s.delete(client)
    print(f"{args.name} removida")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="vetorml.cli")
    sub = parser.add_subparsers(required=True)

    p = sub.add_parser("add-application")
    p.add_argument("slug")
    p.add_argument("--name", required=True)
    p.set_defaults(func=cmd_add_application)

    p = sub.add_parser("create-client")
    p.add_argument("name")
    p.add_argument("--application", required=True)
    p.add_argument("--tenant", action="append", required=True)
    p.set_defaults(func=cmd_create_client)

    sub.add_parser("list-clients").set_defaults(func=cmd_list_clients)

    for name, func in (("disable-client", cmd_disable_client), ("delete-client", cmd_delete_client)):
        p = sub.add_parser(name)
        p.add_argument("name")
        p.set_defaults(func=func)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
