"""Administração de aplicações e credenciais. Roda com a credencial de migração (dona das tabelas).

Uso: python -m vetorml.cli <comando> ...
"""

from __future__ import annotations

import argparse
import re
import sys

from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vetorml.config import Settings
from vetorml.db import build_engine
from vetorml.knowledge.formats import FormatError, detect_format, validate
from vetorml.knowledge.service import Upload, audit, enqueue, store_upload
from vetorml.auth import PERMISSIONS
from vetorml.models import (
    ApiClient,
    Application,
    ClientTenantGrant,
    KnowledgeBase,
    KnowledgeBaseGrant,
    KnowledgeDocument,
    KnowledgeIngestionJob,
)
from vetorml.security import generate_token, hash_token

_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_TENANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _session() -> Session:
    return Session(build_engine(Settings(), "vetorml-cli"))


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
        bad_perm = [p for p in args.permission or [] if p not in PERMISSIONS]
        if bad_perm:
            sys.exit(f"permissão inválida: {bad_perm}")
        client = ApiClient(name=args.name, application_slug=args.application, token_hash=hash_token(token),
                           permissions=sorted(set(args.permission or [])))
        client.tenants = [ClientTenantGrant(tenant_id=t) for t in sorted(set(args.tenant))]
        s.add(client)
    # O token só aparece aqui, uma vez, e vai para stdout para ser redirecionado a um arquivo protegido.
    print(token)


def cmd_list_clients(_: argparse.Namespace) -> None:
    with _session() as s:
        for c in s.scalars(select(ApiClient).order_by(ApiClient.id)):
            tenants = ",".join(sorted(g.tenant_id for g in c.tenants))
            perms = ",".join(c.permissions or [])
            print(f"{c.id}\t{c.name}\t{c.application_slug}\t{'ativo' if c.active else 'inativo'}\t{tenants}\t{perms}")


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


def cmd_set_permissions(args: argparse.Namespace) -> None:
    bad = [p for p in args.permission if p not in PERMISSIONS]
    if bad:
        sys.exit(f"permissão inválida: {bad}")
    with _session() as s, s.begin():
        client = s.scalar(select(ApiClient).where(ApiClient.name == args.name))
        if client is None:
            sys.exit("credencial não encontrada")
        client.permissions = sorted(set(args.permission))
    print(f"{args.name}: {','.join(sorted(set(args.permission))) or '(nenhuma)'}")


def cmd_create_base(args: argparse.Namespace) -> None:
    if not _SLUG.match(args.slug):
        sys.exit("slug inválido")
    if args.scope != "global" and not args.application:
        sys.exit("--application é obrigatório para escopo application/tenant")
    if args.scope == "tenant" and not (args.tenant and _TENANT.match(args.tenant)):
        sys.exit("--tenant válido é obrigatório para escopo tenant")
    with _session() as s, s.begin():
        base = KnowledgeBase(scope=args.scope, application_slug=None if args.scope == "global" else args.application,
                             tenant_id=args.tenant if args.scope == "tenant" else None, slug=args.slug,
                             name=args.name, description=args.description, created_by="cli")
        s.add(base)
        s.flush()
        audit(s, "cli", "base.create", "knowledge_base", base.id, base.application_slug, base.tenant_id,
              scope_kind=args.scope, slug=args.slug)
        print(base.id)


def cmd_grant_base(args: argparse.Namespace) -> None:
    if args.tenant and not _TENANT.match(args.tenant):
        sys.exit("tenant inválido")
    with _session() as s, s.begin():
        base = s.get(KnowledgeBase, args.base_id)
        if base is None or base.scope == "tenant":
            sys.exit("base inexistente ou privada de tenant (bases de tenant não são compartilhadas)")
        s.add(KnowledgeBaseGrant(knowledge_base_id=base.id, application_slug=args.application, tenant_id=args.tenant))
        audit(s, "cli", "base.grant", "knowledge_base", base.id, args.application, args.tenant)
    print(f"base {args.base_id} concedida a {args.application}/{args.tenant or '*'}")


def cmd_revoke_base(args: argparse.Namespace) -> None:
    with _session() as s, s.begin():
        q = select(KnowledgeBaseGrant).where(KnowledgeBaseGrant.knowledge_base_id == args.base_id,
                                             KnowledgeBaseGrant.application_slug == args.application)
        q = q.where(KnowledgeBaseGrant.tenant_id.is_(None) if args.tenant is None
                    else KnowledgeBaseGrant.tenant_id == args.tenant)
        grants = list(s.scalars(q))
        for g in grants:
            s.delete(g)
        audit(s, "cli", "base.revoke", "knowledge_base", args.base_id, args.application, args.tenant)
    print(f"{len(grants)} concessão(ões) removida(s)")


def cmd_list_bases(_: argparse.Namespace) -> None:
    with _session() as s:
        for b in s.scalars(select(KnowledgeBase).order_by(KnowledgeBase.id)):
            grants = s.scalars(select(KnowledgeBaseGrant).where(KnowledgeBaseGrant.knowledge_base_id == b.id)).all()
            g = ",".join(f"{x.application_slug}/{x.tenant_id or '*'}" for x in grants) or "-"
            print(f"{b.id}\t{b.scope}\t{b.application_slug or '-'}\t{b.tenant_id or '-'}\t{b.slug}\t{g}")


def cmd_ingest(args: argparse.Namespace) -> None:
    """Envia um arquivo para qualquer base (inclusive global). O worker processa em seguida."""
    path = Path(args.file)
    data = path.read_bytes()
    settings = Settings()
    if len(data) > settings.max_upload_bytes:
        sys.exit("arquivo acima do limite")
    try:
        fmt = detect_format(path.name, args.format)
        validate(fmt, data)
    except FormatError as exc:
        sys.exit(str(exc))
    with _session() as s, s.begin():
        base = s.get(KnowledgeBase, args.base_id)
        if base is None:
            sys.exit("base inexistente")
        up = Upload(data=data, fmt=fmt.value, filename=path.name, title=args.title, external_id=args.external_id,
                    source="cli", source_uri=args.source_uri, metadata={})
        res = store_upload(s, base, up, "cli", settings.job_max_attempts)
        if not res.deduplicated:
            audit(s, "cli", "document.upload", "knowledge_document", res.document.id, base.application_slug,
                  base.tenant_id, version=res.version.version, checksum=res.version.checksum)
        print(f"documento {res.document.id} versão {res.version.version} "
              f"{'duplicado' if res.deduplicated else f'trabalho {res.job.id if res.job else None}'}")


def cmd_reindex_all(args: argparse.Namespace) -> None:
    """Enfileira reindexação de todos os documentos ativos (ex.: após trocar o modelo ativo)."""
    with _session() as s, s.begin():
        q = select(KnowledgeDocument).where(KnowledgeDocument.deleted_at.is_(None))
        if args.base_id:
            q = q.where(KnowledgeDocument.knowledge_base_id == args.base_id)
        n = 0
        for doc in s.scalars(q):
            enqueue(s, "reindex", doc, doc.current_version_id, "cli", Settings().job_max_attempts)
            n += 1
        audit(s, "cli", "reindex.all", "knowledge_base", args.base_id, None, None, documents=n)
    print(f"{n} documento(s) enfileirado(s)")


def cmd_queue_status(_: argparse.Namespace) -> None:
    with _session() as s:
        rows = s.execute(select(KnowledgeIngestionJob.kind, KnowledgeIngestionJob.status, func.count())
                         .group_by(KnowledgeIngestionJob.kind, KnowledgeIngestionJob.status)
                         .order_by(KnowledgeIngestionJob.kind, KnowledgeIngestionJob.status)).all()
        for kind, st, n in rows:
            print(f"{kind}\t{st}\t{n}")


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
    p.add_argument("--permission", action="append", choices=PERMISSIONS)
    p.set_defaults(func=cmd_create_client)

    p = sub.add_parser("set-permissions")
    p.add_argument("name")
    p.add_argument("--permission", action="append", default=[], choices=PERMISSIONS)
    p.set_defaults(func=cmd_set_permissions)

    p = sub.add_parser("create-base")
    p.add_argument("slug")
    p.add_argument("--name", required=True)
    p.add_argument("--scope", choices=("global", "application", "tenant"), required=True)
    p.add_argument("--application")
    p.add_argument("--tenant")
    p.add_argument("--description")
    p.set_defaults(func=cmd_create_base)

    for name, func_ in (("grant-base", cmd_grant_base), ("revoke-base", cmd_revoke_base)):
        p = sub.add_parser(name)
        p.add_argument("base_id", type=int)
        p.add_argument("--application", required=True)
        p.add_argument("--tenant", help="omitido = todos os tenants da aplicação")
        p.set_defaults(func=func_)

    sub.add_parser("list-bases").set_defaults(func=cmd_list_bases)

    p = sub.add_parser("ingest")
    p.add_argument("base_id", type=int)
    p.add_argument("file")
    p.add_argument("--title")
    p.add_argument("--external-id")
    p.add_argument("--source-uri")
    p.add_argument("--format")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("reindex-all")
    p.add_argument("--base-id", type=int)
    p.set_defaults(func=cmd_reindex_all)

    sub.add_parser("queue-status").set_defaults(func=cmd_queue_status)

    sub.add_parser("list-clients").set_defaults(func=cmd_list_clients)

    for name, func in (("disable-client", cmd_disable_client), ("delete-client", cmd_delete_client)):
        p = sub.add_parser(name)
        p.add_argument("name")
        p.set_defaults(func=func)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
