"""Base de conhecimento: bases, documentos versionados, fragmentos com embeddings, fila de ingestão, busca e auditoria.

Também: permissões granulares nas credenciais, papel do worker e Row-Level Security como defesa adicional.

Revision ID: 0002_knowledge
Revises: 0001_foundation
Create Date: 2026-11-30
"""
from __future__ import annotations

import os
import re
from collections.abc import Sequence

from alembic import op

revision: str = "0002_knowledge"
down_revision: str | None = "0001_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "vetorml"


def _role(env: str, default: str) -> str:
    role = os.environ.get(env, default)
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise ValueError(f"{env} inválido")
    return role


def _exec(sql: str) -> None:
    """Executa no driver (psycopg) sem parâmetros: permite vários comandos e não interpreta ':' como bind."""
    op.get_bind().connection.driver_connection.execute(sql)


def upgrade() -> None:
    api = _role("VETORML_API_ROLE", "vetorml_api")
    worker = _role("VETORML_WORKER_ROLE", "vetorml_worker")
    conn = op.get_bind()
    if conn.exec_driver_sql("SELECT 1 FROM pg_roles WHERE rolname = %s", (worker,)).scalar() is None:
        raise RuntimeError(
            f"papel {worker} não existe: rode scripts/create-worker-role.sh antes desta migração (ver docs/VETORML-02.md)"
        )

    _exec(f"""
    -- Permissões granulares por credencial.
    ALTER TABLE {S}.api_clients ADD COLUMN permissions text[] NOT NULL DEFAULT '{{}}'
        CONSTRAINT ck_api_clients_permissions CHECK (
            permissions <@ ARRAY['knowledge:read','knowledge:write','knowledge:manage','knowledge:search']::text[]);

    -- Busca textual em português, sem acentos (unaccent é extensão confiável: o dono do banco pode criá-la).
    CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA {S};
    CREATE TEXT SEARCH CONFIGURATION {S}.pt_unaccent (COPY = pg_catalog.portuguese);
    ALTER TEXT SEARCH CONFIGURATION {S}.pt_unaccent
        ALTER MAPPING FOR hword, hword_part, word WITH {S}.unaccent, portuguese_stem;

    CREATE TABLE {S}.embedding_models (
        id smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        name text NOT NULL,
        provider text NOT NULL,
        source text NOT NULL,
        revision text NOT NULL,
        artifact text NOT NULL,
        artifact_sha256 text NOT NULL CHECK (artifact_sha256 ~ '^[0-9a-f]{{64}}$'),
        dimension integer NOT NULL CHECK (dimension BETWEEN 8 AND 4096),
        max_tokens integer NOT NULL,
        license text NOT NULL,
        active boolean NOT NULL DEFAULT false,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (name, revision, artifact_sha256)
    );
    CREATE UNIQUE INDEX ux_embedding_models_active ON {S}.embedding_models (active) WHERE active;

    -- Modelo inicial selecionado na VETORML-02 (avaliação em docs/VETORML-02.md).
    INSERT INTO {S}.embedding_models (name, provider, source, revision, artifact, artifact_sha256, dimension,
                                      max_tokens, license, active)
    VALUES ('multilingual-e5-small', 'onnxruntime', 'intfloat/multilingual-e5-small',
            '614241f622f53c4eeff9890bdc4f31cfecc418b3', 'onnx/model_qint8_avx512_vnni.onnx',
            'dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88', 384, 512, 'MIT', true);

    CREATE TABLE {S}.knowledge_bases (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        scope text NOT NULL CHECK (scope IN ('global','application','tenant')),
        application_slug varchar(64) REFERENCES {S}.applications(slug) ON DELETE RESTRICT,
        tenant_id text CHECK (tenant_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{{0,127}}$'),
        slug text NOT NULL CHECK (slug ~ '^[a-z0-9][a-z0-9_-]{{0,63}}$'),
        name text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
        description text CHECK (length(description) <= 2000),
        active boolean NOT NULL DEFAULT true,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ck_kb_scope_owner CHECK (
            (scope = 'global' AND application_slug IS NULL AND tenant_id IS NULL) OR
            (scope = 'application' AND application_slug IS NOT NULL AND tenant_id IS NULL) OR
            (scope = 'tenant' AND application_slug IS NOT NULL AND tenant_id IS NOT NULL))
    );
    CREATE UNIQUE INDEX ux_kb_owner_slug ON {S}.knowledge_bases
        (scope, coalesce(application_slug, ''), coalesce(tenant_id, ''), slug);
    CREATE INDEX ix_kb_app_tenant ON {S}.knowledge_bases (application_slug, tenant_id);

    CREATE TABLE {S}.knowledge_base_grants (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        knowledge_base_id bigint NOT NULL REFERENCES {S}.knowledge_bases(id) ON DELETE CASCADE,
        application_slug varchar(64) NOT NULL REFERENCES {S}.applications(slug) ON DELETE CASCADE,
        tenant_id text CHECK (tenant_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{{0,127}}$'),
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE UNIQUE INDEX ux_kb_grants ON {S}.knowledge_base_grants
        (knowledge_base_id, application_slug, coalesce(tenant_id, ''));
    CREATE INDEX ix_kb_grants_app ON {S}.knowledge_base_grants (application_slug, tenant_id);

    CREATE TABLE {S}.knowledge_documents (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        knowledge_base_id bigint NOT NULL REFERENCES {S}.knowledge_bases(id) ON DELETE RESTRICT,
        external_id text CHECK (length(external_id) <= 200),
        title text NOT NULL CHECK (length(title) BETWEEN 1 AND 300),
        source text NOT NULL CHECK (length(source) <= 100),
        source_uri text CHECK (length(source_uri) <= 1000),
        status text NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','processing','ready','failed','deleted')),
        current_version_id bigint,
        latest_version integer NOT NULL DEFAULT 0,
        metadata jsonb NOT NULL DEFAULT '{{}}' CHECK (jsonb_typeof(metadata) = 'object'),
        deleted_at timestamptz,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ix_docs_kb ON {S}.knowledge_documents (knowledge_base_id) WHERE deleted_at IS NULL;
    CREATE UNIQUE INDEX ux_docs_external ON {S}.knowledge_documents (knowledge_base_id, external_id)
        WHERE deleted_at IS NULL AND external_id IS NOT NULL;

    CREATE TABLE {S}.knowledge_document_versions (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        document_id bigint NOT NULL REFERENCES {S}.knowledge_documents(id) ON DELETE CASCADE,
        knowledge_base_id bigint NOT NULL REFERENCES {S}.knowledge_bases(id) ON DELETE RESTRICT,
        version integer NOT NULL CHECK (version >= 1),
        checksum text NOT NULL CHECK (checksum ~ '^[0-9a-f]{{64}}$'),
        format text NOT NULL CHECK (format IN ('txt','markdown','pdf','html','docx','json')),
        filename text CHECK (length(filename) <= 255),
        size_bytes integer NOT NULL CHECK (size_bytes > 0),
        content bytea NOT NULL,
        status text NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','processing','ready','failed','superseded')),
        error text,
        extracted_chars integer,
        chunk_count integer,
        embedding_model_id smallint REFERENCES {S}.embedding_models(id),
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        processed_at timestamptz,
        UNIQUE (document_id, version)
    );
    CREATE INDEX ix_versions_kb_checksum ON {S}.knowledge_document_versions (knowledge_base_id, checksum);
    ALTER TABLE {S}.knowledge_documents ADD CONSTRAINT fk_docs_current_version
        FOREIGN KEY (current_version_id) REFERENCES {S}.knowledge_document_versions(id) DEFERRABLE INITIALLY DEFERRED;

    -- Dimensão não fixada na coluna: cada linha guarda o modelo que a gerou, e a busca só compara vetores do
    -- modelo ativo (nunca mistura embeddings incompatíveis). O CHECK garante a coerência da dimensão.
    CREATE TABLE {S}.knowledge_chunks (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        knowledge_base_id bigint NOT NULL REFERENCES {S}.knowledge_bases(id) ON DELETE RESTRICT,
        document_id bigint NOT NULL REFERENCES {S}.knowledge_documents(id) ON DELETE CASCADE,
        document_version_id bigint NOT NULL REFERENCES {S}.knowledge_document_versions(id) ON DELETE CASCADE,
        ordinal integer NOT NULL,
        section text,
        page integer,
        context text,
        content text NOT NULL,
        word_count integer NOT NULL,
        token_count integer NOT NULL,
        embedding_model_id smallint NOT NULL REFERENCES {S}.embedding_models(id),
        embedding public.vector NOT NULL,
        active boolean NOT NULL DEFAULT true,
        tsv tsvector GENERATED ALWAYS AS (
            setweight(to_tsvector('{S}.pt_unaccent'::regconfig, coalesce(context, '')), 'B') ||
            setweight(to_tsvector('{S}.pt_unaccent'::regconfig, content), 'A')) STORED,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (document_version_id, embedding_model_id, ordinal)
    );
    CREATE INDEX ix_chunks_kb ON {S}.knowledge_chunks (knowledge_base_id, embedding_model_id) WHERE active;
    CREATE INDEX ix_chunks_doc ON {S}.knowledge_chunks (document_id);
    CREATE INDEX ix_chunks_tsv ON {S}.knowledge_chunks USING gin (tsv);

    CREATE OR REPLACE FUNCTION {S}.check_chunk_dimension() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF public.vector_dims(NEW.embedding) <> (SELECT dimension FROM {S}.embedding_models
                                                 WHERE id = NEW.embedding_model_id) THEN
            RAISE EXCEPTION 'dimensão do embedding incompatível com o modelo %', NEW.embedding_model_id;
        END IF;
        RETURN NEW;
    END $$;
    CREATE TRIGGER trg_chunk_dimension BEFORE INSERT OR UPDATE OF embedding, embedding_model_id
        ON {S}.knowledge_chunks FOR EACH ROW EXECUTE FUNCTION {S}.check_chunk_dimension();

    CREATE TABLE {S}.knowledge_ingestion_jobs (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        kind text NOT NULL CHECK (kind IN ('ingest','reindex','purge')),
        knowledge_base_id bigint NOT NULL REFERENCES {S}.knowledge_bases(id) ON DELETE RESTRICT,
        document_id bigint NOT NULL REFERENCES {S}.knowledge_documents(id) ON DELETE CASCADE,
        document_version_id bigint REFERENCES {S}.knowledge_document_versions(id) ON DELETE CASCADE,
        status text NOT NULL DEFAULT 'queued'
            CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
        attempts integer NOT NULL DEFAULT 0,
        max_attempts integer NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 10),
        run_after timestamptz NOT NULL DEFAULT now(),
        locked_by text,
        locked_until timestamptz,
        last_error text CHECK (length(last_error) <= 500),
        result jsonb,
        requested_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        started_at timestamptz,
        finished_at timestamptz
    );
    -- Idempotência: no máximo um trabalho pendente por documento e tipo.
    CREATE UNIQUE INDEX ux_jobs_pending ON {S}.knowledge_ingestion_jobs (document_id, kind)
        WHERE status IN ('queued','running');
    CREATE INDEX ix_jobs_claim ON {S}.knowledge_ingestion_jobs (run_after, id) WHERE status IN ('queued','running');

    CREATE TABLE {S}.knowledge_search_logs (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        client_id bigint NOT NULL,
        application_slug text NOT NULL,
        tenant_id text NOT NULL,
        query_sha256 text NOT NULL,
        query_chars integer NOT NULL,
        mode text NOT NULL,
        top_k integer NOT NULL,
        knowledge_base_ids bigint[] NOT NULL,
        result_count integer NOT NULL,
        top_similarity double precision,
        no_evidence boolean NOT NULL,
        duration_ms double precision NOT NULL,
        embedding_model_id smallint,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ix_search_logs_scope ON {S}.knowledge_search_logs (application_slug, tenant_id, created_at);

    CREATE TABLE {S}.knowledge_audit_log (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        actor text NOT NULL,
        application_slug text,
        tenant_id text,
        action text NOT NULL,
        object_type text NOT NULL,
        object_id bigint,
        details jsonb NOT NULL DEFAULT '{{}}',
        request_id text,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ix_audit_scope ON {S}.knowledge_audit_log (application_slug, tenant_id, created_at);

    -- ---------------------------------------------------------------- Row-Level Security
    -- Defesa adicional: a autorização principal está na aplicação. A API fixa, por transação,
    -- vetorml.application e vetorml.tenant_id (set_config local); sem eles, a API não enxerga nada.
    -- O dono das tabelas (vetorml_migrator) não é afetado (sem FORCE); o worker tem política própria.
    CREATE FUNCTION {S}.granted_kb_ids() RETURNS bigint[] LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog AS $$
        SELECT coalesce(array_agg(g.knowledge_base_id), '{{}}')
        FROM {S}.knowledge_base_grants g
        WHERE g.application_slug = current_setting('vetorml.application', true)
          AND (g.tenant_id IS NULL OR g.tenant_id = current_setting('vetorml.tenant_id', true))
    $$;
    CREATE FUNCTION {S}.accessible_kb_ids() RETURNS bigint[] LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog AS $$
        SELECT coalesce(array_agg(b.id), '{{}}')
        FROM {S}.knowledge_bases b
        WHERE (b.application_slug = current_setting('vetorml.application', true)
               AND (b.scope = 'application' OR b.tenant_id = current_setting('vetorml.tenant_id', true)))
           OR b.id = ANY({S}.granted_kb_ids())
    $$;
    REVOKE ALL ON FUNCTION {S}.granted_kb_ids(), {S}.accessible_kb_ids() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {S}.granted_kb_ids(), {S}.accessible_kb_ids() TO {api};

    ALTER TABLE {S}.knowledge_bases ENABLE ROW LEVEL SECURITY;
    CREATE POLICY api_kb ON {S}.knowledge_bases TO {api}
        USING ((application_slug = current_setting('vetorml.application', true)
                AND (scope = 'application' OR tenant_id = current_setting('vetorml.tenant_id', true)))
               OR id = ANY(CAST((SELECT {S}.granted_kb_ids()) AS bigint[])))
        WITH CHECK (scope <> 'global' AND application_slug = current_setting('vetorml.application', true)
                    AND (scope = 'application' OR tenant_id = current_setting('vetorml.tenant_id', true)));
    CREATE POLICY worker_kb ON {S}.knowledge_bases TO {worker} USING (true);
    """)

    for table in ("knowledge_documents", "knowledge_document_versions", "knowledge_chunks", "knowledge_ingestion_jobs"):
        _exec(f"""
        ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY api_scope ON {S}.{table} TO {api}
            USING (knowledge_base_id = ANY(CAST((SELECT {S}.accessible_kb_ids()) AS bigint[])))
            WITH CHECK (knowledge_base_id = ANY(CAST((SELECT {S}.accessible_kb_ids()) AS bigint[])));
        CREATE POLICY worker_all ON {S}.{table} TO {worker} USING (true) WITH CHECK (true);
        """)

    for table in ("knowledge_search_logs", "knowledge_audit_log"):
        _exec(f"""
        ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY api_scope ON {S}.{table} TO {api}
            USING (application_slug = current_setting('vetorml.application', true)
                   AND tenant_id = current_setting('vetorml.tenant_id', true))
            WITH CHECK (application_slug = current_setting('vetorml.application', true)
                        AND tenant_id = current_setting('vetorml.tenant_id', true));
        CREATE POLICY worker_all ON {S}.{table} TO {worker} USING (true) WITH CHECK (true);
        """)

    # ---------------------------------------------------------------- privilégios mínimos
    _exec(f"""
    GRANT USAGE ON SCHEMA {S} TO {worker};
    GRANT SELECT ON {S}.alembic_version, {S}.applications TO {worker};

    -- API: lê o catálogo; cria bases/documentos/versões/trabalhos; atualiza só o estado do documento.
    -- Nenhum DELETE: a exclusão é lógica e a remoção física dos fragmentos é feita pelo worker.
    GRANT SELECT ON {S}.embedding_models, {S}.knowledge_base_grants TO {api};
    GRANT SELECT, INSERT ON {S}.knowledge_bases, {S}.knowledge_document_versions,
        {S}.knowledge_ingestion_jobs TO {api};
    GRANT SELECT, INSERT ON {S}.knowledge_documents TO {api};
    GRANT UPDATE (title, source_uri, status, latest_version, metadata, deleted_at, updated_at)
        ON {S}.knowledge_documents TO {api};
    GRANT SELECT ON {S}.knowledge_chunks TO {api};
    -- SELECT é exigido pelo INSERT ... RETURNING id do ORM; o RLS limita ao próprio aplicação/tenant.
    GRANT SELECT, INSERT ON {S}.knowledge_search_logs, {S}.knowledge_audit_log TO {api};

    -- Worker: processa a fila, grava fragmentos e atualiza estados. Não cria bases nem credenciais.
    GRANT SELECT ON {S}.embedding_models, {S}.knowledge_bases, {S}.knowledge_base_grants TO {worker};
    GRANT SELECT, UPDATE ON {S}.knowledge_documents, {S}.knowledge_document_versions,
        {S}.knowledge_ingestion_jobs TO {worker};
    GRANT SELECT, INSERT, UPDATE, DELETE ON {S}.knowledge_chunks TO {worker};
    GRANT SELECT, INSERT ON {S}.knowledge_audit_log TO {worker};
    GRANT EXECUTE ON FUNCTION {S}.check_chunk_dimension() TO {worker};
    """)


def downgrade() -> None:
    _exec(f"""
    DROP TABLE IF EXISTS {S}.knowledge_audit_log, {S}.knowledge_search_logs, {S}.knowledge_ingestion_jobs,
        {S}.knowledge_chunks CASCADE;
    ALTER TABLE {S}.knowledge_documents DROP CONSTRAINT IF EXISTS fk_docs_current_version;
    DROP TABLE IF EXISTS {S}.knowledge_document_versions, {S}.knowledge_documents, {S}.knowledge_base_grants,
        {S}.knowledge_bases, {S}.embedding_models CASCADE;
    DROP FUNCTION IF EXISTS {S}.accessible_kb_ids(), {S}.granted_kb_ids(), {S}.check_chunk_dimension();
    DROP TEXT SEARCH CONFIGURATION IF EXISTS {S}.pt_unaccent;
    DROP EXTENSION IF EXISTS unaccent;
    ALTER TABLE {S}.api_clients DROP COLUMN IF EXISTS permissions;
    """)
