"""Administração de aplicações e credenciais. Roda com a credencial de migração (dona das tabelas).

Uso: python -m vetorml.cli <comando> ...
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime

from pathlib import Path

from sqlalchemy import case, func, select, text
from sqlalchemy.orm import Session

from vetorml.config import Settings
from vetorml.db import build_engine
from vetorml.knowledge.formats import FormatError, detect_format, validate
from vetorml.knowledge.service import Upload, audit, enqueue, store_upload
from vetorml.auth import PERMISSIONS
from vetorml.classification.catalog import MAX_REGEX_LENGTH
from vetorml.classification.text import normalize
from vetorml.models import (
    ApiClient,
    ClassificationFeedback,
    ClassificationResult,
    IntentExampleRow,
    IntentRow,
    IntentRuleRow,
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


_STATS_SQL = text("""
WITH b AS (
    SELECT id FROM vetorml.knowledge_bases WHERE application_slug = :app AND active
), d AS (
    SELECT d.* FROM vetorml.knowledge_documents d JOIN b ON b.id = d.knowledge_base_id
), j AS (
    SELECT j.status FROM vetorml.knowledge_ingestion_jobs j JOIN b ON b.id = j.knowledge_base_id
), l AS (
    SELECT no_evidence, duration_ms FROM vetorml.knowledge_search_logs
     WHERE application_slug = :app AND created_at >= now() - make_interval(days => :days)
)
SELECT (SELECT count(*) FROM b) AS bases,
       (SELECT count(*) FROM vetorml.knowledge_base_grants g WHERE g.application_slug = :app) AS grants,
       (SELECT count(*) FROM d WHERE deleted_at IS NULL AND status = 'ready') AS topics_active,
       (SELECT count(*) FROM d WHERE deleted_at IS NULL AND status <> 'ready') AS topics_not_ready,
       (SELECT count(*) FROM d WHERE deleted_at IS NOT NULL) AS topics_deleted,
       (SELECT max(updated_at) FROM d) AS last_sync,
       (SELECT coalesce(sum(latest_version), 0) FROM d) AS versions_applied,
       (SELECT max(source_version) FROM d) AS max_source_version,
       (SELECT count(*) FROM j WHERE status IN ('queued', 'running')) AS jobs_pending,
       (SELECT count(*) FROM j WHERE status = 'failed') AS jobs_failed,
       (SELECT count(*) FROM l) AS searches,
       (SELECT count(*) FROM l WHERE NOT no_evidence) AS answered,
       (SELECT count(*) FROM l WHERE no_evidence) AS abstained,
       (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) FROM l) AS latency_p50,
       (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) FROM l) AS latency_p95
""")


def cmd_knowledge_stats(args: argparse.Namespace) -> None:
    """Indicadores centralizados de conhecimento por aplicação (VETORML-13). Sem perguntas nem conteúdo."""
    with _session() as s:
        apps = [args.application] if args.application else list(s.scalars(select(Application.slug).order_by(Application.slug)))
        out: dict[str, dict[str, object]] = {}
        for app in apps:
            row = s.execute(_STATS_SQL, {"app": app, "days": args.days}).mappings().one()
            out[app] = {k: (v.isoformat() if isinstance(v, datetime) else round(v, 1) if isinstance(v, float) else v)
                        for k, v in row.items()}
    if args.json:
        print(json.dumps({"days": args.days, "applications": out,
                          "_nota": "Avaliações útil/não útil ficam na aplicação (help_assistant_answers). "
                                   "Consumo de recursos: docker stats dos serviços api, worker e db."},
                         ensure_ascii=False, indent=1))
        return
    cols = list(next(iter(out.values())).keys()) if out else []
    print("aplicação\t" + "\t".join(cols))
    for app, row in out.items():
        print(app + "\t" + "\t".join("—" if row[c] is None else str(row[c]) for c in cols))


# ---------------------------------------------------------------- classificação (VETORML-03)


def cmd_list_intents(args: argparse.Namespace) -> None:
    with _session() as s:
        q = select(IntentRow).order_by(IntentRow.scope, IntentRow.application_slug, IntentRow.tenant_id, IntentRow.slug)
        if args.application:
            q = q.where((IntentRow.application_slug == args.application) | (IntentRow.scope == "global"))
        for i in s.scalars(q):
            n_rules = s.scalar(select(func.count()).where(IntentRuleRow.intent_id == i.id, IntentRuleRow.active))
            n_ex = s.scalar(select(func.count()).where(IntentExampleRow.intent_id == i.id, IntentExampleRow.active))
            print(f"{i.id}\t{i.scope}\t{i.application_slug or '-'}\t{i.tenant_id or '-'}\t{i.slug}\t{i.category}\t"
                  f"{'ativa' if i.active else 'inativa'}\tregras={n_rules}\texemplos={n_ex}")


def cmd_add_intent_rule(args: argparse.Namespace) -> None:
    """Regex só por aqui (padrões revisados por quem administra). Palavra-chave é normalizada."""
    if not 0 < args.weight <= 1:
        sys.exit("peso deve estar em (0, 1]")
    pattern = args.pattern
    if args.kind == "regex":
        if len(pattern) > MAX_REGEX_LENGTH:
            sys.exit("regex longa demais")
        try:
            re.compile(pattern)
        except re.error as exc:
            sys.exit(f"regex inválida: {exc}")
    else:
        stem = pattern.endswith("*")
        pattern = normalize(pattern.rstrip("*")) + ("*" if stem else "")
        if len(pattern.rstrip("*")) < 2:
            sys.exit("palavra-chave muito curta")
    with _session() as s, s.begin():
        intent = s.get(IntentRow, args.intent_id)
        if intent is None:
            sys.exit("intenção inexistente")
        rule = IntentRuleRow(intent_id=intent.id, kind=args.kind, pattern=pattern, weight=args.weight,
                             negatable=args.negatable, created_by="cli")
        s.add(rule)
        intent.updated_at = datetime.now().astimezone()
        s.flush()
        audit(s, "cli", "intent.rule.add", "intent", intent.id, intent.application_slug, intent.tenant_id,
              rule_id=rule.id, kind=args.kind)
        print(rule.id)


def cmd_classification_metrics(args: argparse.Namespace) -> None:
    result = ClassificationResult
    feedback = ClassificationFeedback
    confidence = case(
        (result.score < 0.5, "0–0.49"),
        (result.score < 0.8, "0.5–0.79"),
        else_="0.8–1",
    )
    with _session() as s:
        classifications = s.execute(
            select(
                result.channel,
                result.primary_intent,
                confidence.label("score_band"),
                func.count().label("total"),
                func.count().filter(result.unknown).label("inconclusive"),
                func.count().filter(result.needs_review).label("needs_review"),
                func.count().filter(result.degraded).label("degraded"),
                func.avg(result.duration_ms).label("mean_ms"),
                func.percentile_cont(0.95).within_group(result.duration_ms).label("p95_ms"),
            )
            .where(result.application_slug == args.application, result.tenant_id == args.tenant)
            .group_by(result.channel, result.primary_intent, confidence)
            .order_by(result.channel, result.primary_intent, confidence)
        ).mappings().all()
        reviews = s.execute(
            select(
                feedback.status,
                feedback.source_reliability,
                func.count().label("total"),
                func.count().filter(feedback.decision_trace_id.is_not(None)).label("linked_to_decision"),
                func.count().filter(feedback.is_correct).label("reported_correct"),
            )
            .where(feedback.application_slug == args.application, feedback.tenant_id == args.tenant)
            .group_by(feedback.status, feedback.source_reliability)
            .order_by(feedback.status, feedback.source_reliability)
        ).mappings().all()
        scope = {"app": args.application, "tenant": args.tenant}
        signals = s.execute(text("""
            SELECT signal, count(*) AS total, count(DISTINCT trace_id) AS decisions
            FROM vetorml.decision_feedback
            WHERE application_slug = :app AND tenant_id = :tenant AND signal IS NOT NULL
            GROUP BY signal ORDER BY signal
        """), scope).mappings().all()
        provider_errors = s.scalar(text("""
            SELECT count(*) FROM vetorml.decision_provider_usage
            WHERE application_slug = :app AND tenant_id = :tenant AND status <> 'ok'
        """), scope)
        reviewed = s.execute(
            select(func.count(), func.count().filter(feedback.is_correct))
            .where(feedback.application_slug == args.application, feedback.tenant_id == args.tenant,
                   feedback.status.in_(("approved", "incorporated")), feedback.source_reliability == "verified")
        ).one()
    print(json.dumps({
        "classifications": [dict(row) for row in classifications],
        "feedback": [dict(row) for row in reviews],
        "signals": [dict(row) for row in signals],
        "provider_errors": provider_errors,
        # Precisão só sobre revisões humanas verificadas; sem revisões, null (nunca 0 ou 100% enganosos).
        "reviewed_accuracy": {"reviewed": reviewed[0], "correct": reviewed[1],
                              "rate": round(reviewed[1] / reviewed[0], 4) if reviewed[0] else None},
    }, ensure_ascii=False, default=float))


def cmd_feedback_list(args: argparse.Namespace) -> None:
    with _session() as s:
        q = (select(ClassificationFeedback, ClassificationResult.primary_intent)
             .join(ClassificationResult, ClassificationResult.id == ClassificationFeedback.result_id)
             .where(ClassificationFeedback.status == args.status).order_by(ClassificationFeedback.id).limit(args.limit))
        if args.application:
            q = q.where(ClassificationFeedback.application_slug == args.application)
        for fb, predicted in s.execute(q):
            print(f"{fb.id}\t{fb.application_slug}\t{fb.tenant_id}\tprevisto={predicted}\t"
                  f"{'correto' if fb.is_correct else 'corrigido=' + ','.join(fb.correct_intents)}\t"
                  f"{'com texto' if fb.message_text else 'sem texto'}")


def cmd_feedback_review(args: argparse.Namespace) -> None:
    """Curadoria humana. Com --promote, o texto (se enviado) vira exemplo da intenção corrigida no MESMO escopo
    do tenant que enviou: nunca alimenta intenções globais automaticamente."""
    with _session() as s, s.begin():
        fb = s.get(ClassificationFeedback, args.feedback_id, with_for_update=True)
        if fb is None:
            sys.exit("feedback inexistente")
        if args.incorporate and (fb.status != "approved" or fb.source_reliability != "verified"):
            sys.exit("incorporação exige aprovação e verificação anteriores")
        if fb.status == "incorporated":
            sys.exit("feedback já incorporado")
        fb.status = "incorporated" if args.incorporate else ("approved" if args.approve else "rejected")
        if args.approve:
            fb.source_reliability = "verified"
        fb.reviewed_by = args.reviewer
        fb.reviewed_at = datetime.now().astimezone()
        promoted = None
        if args.approve and args.promote:
            if not fb.message_text or len(fb.correct_intents) != 1:
                sys.exit("--promote exige texto enviado e exatamente uma intenção corrigida")
            intent = s.scalar(select(IntentRow).where(
                IntentRow.slug == fb.correct_intents[0], IntentRow.scope == "tenant",
                IntentRow.application_slug == fb.application_slug, IntentRow.tenant_id == fb.tenant_id))
            if intent is None:
                sys.exit("o tenant não tem intenção própria com esse slug; crie-a antes (pela API) para promover")
            ex = IntentExampleRow(intent_id=intent.id, text=fb.message_text[:500], source="feedback",
                                  created_by=f"cli:{args.reviewer}")
            s.add(ex)
            intent.updated_at = datetime.now().astimezone()
            s.flush()
            promoted = ex.id
        audit(s, "cli", "classification.feedback.review", "classification_feedback", fb.id, fb.application_slug,
              fb.tenant_id, status=fb.status, reviewer=args.reviewer, promoted_example=promoted)
        status = fb.status
    print(f"feedback {args.feedback_id}: {status}" + (f", exemplo {promoted}" if promoted else ""))


def cmd_export_feedback(args: argparse.Namespace) -> None:
    """Exporta feedback verificado de um único escopo para curadoria offline."""
    with _session() as s:
        q = select(ClassificationFeedback).where(
            ClassificationFeedback.status == "approved", ClassificationFeedback.source_reliability == "verified",
            ClassificationFeedback.message_text.is_not(None), ClassificationFeedback.application_slug == args.application,
            ClassificationFeedback.tenant_id == args.tenant,
        ).order_by(ClassificationFeedback.id)
        for fb in s.scalars(q):
            result = s.get(ClassificationResult, fb.result_id)
            labels = fb.correct_intents if not fb.is_correct else [result.primary_intent if result else None]
            print(json.dumps({"feedback_id": fb.id, "application": fb.application_slug, "tenant_id": fb.tenant_id,
                              "channel": result.channel if result else None, "text": fb.message_text,
                              "labels": labels}, ensure_ascii=False))


def cmd_export_dataset(args: argparse.Namespace) -> None:
    """Dataset versionado e reprodutível de um único escopo (VETORML-09.2). Não treina."""
    from vetorml import dataset

    as_of = datetime.fromisoformat(args.as_of)
    with _session() as s:
        data = dataset.build(s, args.application, args.tenant, as_of, args.seed)
    manifest = dataset.write(data, Path(args.out), args.version)
    print(json.dumps({key: manifest[key] for key in ("version", "content_sha256", "files", "stats")},
                     ensure_ascii=False))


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

    p = sub.add_parser("knowledge-stats", help="Indicadores de conhecimento por aplicação (VETORML-13)")
    p.add_argument("--application")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_knowledge_stats)

    sub.add_parser("list-clients").set_defaults(func=cmd_list_clients)

    p = sub.add_parser("classification-metrics")
    p.add_argument("--application", required=True)
    p.add_argument("--tenant", required=True)
    p.set_defaults(func=cmd_classification_metrics)

    p = sub.add_parser("export-dataset")
    p.add_argument("--application", required=True)
    p.add_argument("--tenant", required=True)
    p.add_argument("--as-of", required=True, help="Corte ISO 8601 com fuso, ex.: 2026-12-01T00:00:00+00:00")
    p.add_argument("--seed", default="vetorml-split-v1")
    p.add_argument("--out", required=True, help="Diretório base; a versão vira subdiretório novo.")
    p.add_argument("--version", help="Rótulo da versão (padrão: prefixo do hash do conteúdo).")
    p.set_defaults(func=cmd_export_dataset)

    p = sub.add_parser("list-intents")
    p.add_argument("--application")
    p.set_defaults(func=cmd_list_intents)

    p = sub.add_parser("add-intent-rule")
    p.add_argument("intent_id", type=int)
    p.add_argument("pattern")
    p.add_argument("--kind", choices=("keyword", "regex"), default="keyword")
    p.add_argument("--weight", type=float, default=0.7)
    p.add_argument("--negatable", action="store_true")
    p.set_defaults(func=cmd_add_intent_rule)

    p = sub.add_parser("feedback-list")
    p.add_argument("--status", choices=("pending", "approved", "rejected", "incorporated"), default="pending")
    p.add_argument("--application")
    p.add_argument("--limit", type=int, default=100)
    p.set_defaults(func=cmd_feedback_list)

    p = sub.add_parser("feedback-review")
    p.add_argument("feedback_id", type=int)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--approve", action="store_true")
    g.add_argument("--reject", action="store_true")
    g.add_argument("--incorporate", action="store_true")
    p.add_argument("--promote", action="store_true", help="aprovado + texto: vira exemplo da intenção do tenant")
    p.add_argument("--reviewer", required=True)
    p.set_defaults(func=cmd_feedback_review)

    p = sub.add_parser("export-feedback")
    p.add_argument("--application", required=True)
    p.add_argument("--tenant", required=True)
    p.set_defaults(func=cmd_export_feedback)

    for name, func in (("disable-client", cmd_disable_client), ("delete-client", cmd_delete_client)):
        p = sub.add_parser(name)
        p.add_argument("name")
        p.set_defaults(func=func)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
