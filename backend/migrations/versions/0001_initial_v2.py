"""Initial Visual Knowledge V2 schema."""
from __future__ import annotations

from alembic import op

revision = "0001_initial_v2"
down_revision = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE app_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE UNIQUE INDEX projects_name_unique ON projects (lower(name));
        INSERT INTO projects (id, name) VALUES ('ungrouped', '未分组');

        CREATE TABLE sites (
            id TEXT PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            entry_url TEXT NOT NULL DEFAULT '',
            canonical_url TEXT NOT NULL DEFAULT '',
            origin_url TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            disciplines JSONB NOT NULL DEFAULT '[]'::jsonb,
            image_types TEXT NOT NULL DEFAULT '',
            estimated_scale TEXT NOT NULL DEFAULT '',
            estimated_total INTEGER NOT NULL DEFAULT 0,
            license TEXT NOT NULL DEFAULT '',
            acquisition TEXT NOT NULL DEFAULT '',
            priority TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            access_policy TEXT NOT NULL DEFAULT 'auto',
            extra_hosts JSONB NOT NULL DEFAULT '[]'::jsonb,
            collection_status TEXT NOT NULL DEFAULT 'discovered',
            exhaustion_reason TEXT NOT NULL DEFAULT '',
            auto_process_ai BOOLEAN NOT NULL DEFAULT false,
            schedule_enabled BOOLEAN NOT NULL DEFAULT false,
            schedule_interval_days INTEGER NOT NULL DEFAULT 7,
            next_run_at TIMESTAMPTZ,
            last_run_at TIMESTAMPTZ,
            active_adapter_id TEXT,
            target_subject TEXT NOT NULL DEFAULT '',
            target_topic TEXT NOT NULL DEFAULT '',
            discovered_count INTEGER NOT NULL DEFAULT 0,
            ingested_count INTEGER NOT NULL DEFAULT 0,
            deduped_count INTEGER NOT NULL DEFAULT 0,
            filtered_quality_count INTEGER NOT NULL DEFAULT 0,
            filtered_vision_count INTEGER NOT NULL DEFAULT 0,
            retryable_failed_count INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            needs_coverage_check BOOLEAN NOT NULL DEFAULT false,
            deleted_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX sites_status_idx ON sites (collection_status) WHERE deleted_at IS NULL;
        CREATE INDEX sites_schedule_idx ON sites (schedule_enabled, next_run_at) WHERE deleted_at IS NULL;

        CREATE TABLE site_aliases (
            normalized_url TEXT PRIMARY KEY,
            site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX site_aliases_site_idx ON site_aliases (site_id);

        CREATE TABLE site_scopes (
            id TEXT PRIMARY KEY,
            site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
            scope_key TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            entry_url TEXT NOT NULL,
            estimated_items INTEGER NOT NULL DEFAULT 0,
            discovered_items INTEGER NOT NULL DEFAULT 0,
            ingested_items INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            cursor TEXT NOT NULL DEFAULT '',
            pages_scanned INTEGER NOT NULL DEFAULT 0,
            retry_pages_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            last_error TEXT NOT NULL DEFAULT '',
            last_run_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_site_scope_key UNIQUE (site_id, scope_key)
        );
        CREATE INDEX site_scopes_site_status_idx ON site_scopes (site_id, status);

        CREATE TABLE site_scope_pages (
            scope_id TEXT NOT NULL REFERENCES site_scopes(id) ON DELETE CASCADE,
            url TEXT NOT NULL,
            PRIMARY KEY (scope_id, url)
        );

        CREATE TABLE site_adapters (
            id TEXT PRIMARY KEY,
            site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            origin TEXT NOT NULL DEFAULT 'agent_generated',
            manifest_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            script_code TEXT NOT NULL DEFAULT '',
            script_sha256 TEXT NOT NULL DEFAULT '',
            strategy_summary TEXT NOT NULL DEFAULT '',
            verification_status TEXT NOT NULL DEFAULT 'draft',
            verification_report_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            enabled BOOLEAN NOT NULL DEFAULT true,
            disabled_reason TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_site_adapter_version UNIQUE (site_id, version)
        );
        CREATE INDEX site_adapters_site_idx ON site_adapters (site_id, version DESC);

        CREATE TABLE collection_runs (
            id TEXT PRIMARY KEY,
            site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
            adapter_id TEXT REFERENCES site_adapters(id) ON DELETE SET NULL,
            trigger_kind TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            target_images INTEGER NOT NULL DEFAULT 0,
            pages_scanned INTEGER NOT NULL DEFAULT 0,
            items_discovered INTEGER NOT NULL DEFAULT 0,
            items_ingested INTEGER NOT NULL DEFAULT 0,
            items_deduped INTEGER NOT NULL DEFAULT 0,
            items_filtered_quality INTEGER NOT NULL DEFAULT 0,
            items_filtered_vision INTEGER NOT NULL DEFAULT 0,
            items_failed INTEGER NOT NULL DEFAULT 0,
            bytes_downloaded BIGINT NOT NULL DEFAULT 0,
            summary TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            started_at TIMESTAMPTZ,
            finished_at TIMESTAMPTZ
        );
        CREATE INDEX collection_runs_site_idx ON collection_runs (site_id, created_at DESC);
        CREATE INDEX collection_runs_status_idx ON collection_runs (status);

        CREATE TABLE collection_run_events (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES collection_runs(id) ON DELETE CASCADE,
            scope_id TEXT,
            stage TEXT NOT NULL,
            status TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX collection_run_events_run_idx ON collection_run_events (run_id, id DESC);

        CREATE TABLE site_seen_items (
            site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
            item_key TEXT NOT NULL,
            PRIMARY KEY (site_id, item_key)
        );

        CREATE TABLE delivery_batches (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL DEFAULT 'ungrouped' REFERENCES projects(id),
            name TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'delivery',
            description TEXT NOT NULL DEFAULT '',
            archived_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX delivery_batches_project_idx ON delivery_batches (project_id, archived_at, created_at DESC);

        CREATE TABLE assets (
            id TEXT PRIMARY KEY,
            storage_backend TEXT NOT NULL DEFAULT 'local',
            storage_key TEXT NOT NULL,
            original_filename TEXT NOT NULL,
            mime_type TEXT NOT NULL DEFAULT 'image/jpeg',
            sha256 TEXT NOT NULL DEFAULT '',
            pixel_sha256 TEXT NOT NULL DEFAULT '',
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            byte_size BIGINT NOT NULL DEFAULT 0,
            quality TEXT NOT NULL DEFAULT 'pass',
            quality_note TEXT NOT NULL DEFAULT '',
            source_site_id TEXT REFERENCES sites(id) ON DELETE SET NULL,
            source_scope_id TEXT REFERENCES site_scopes(id) ON DELETE SET NULL,
            source_run_id TEXT REFERENCES collection_runs(id) ON DELETE SET NULL,
            delivery_batch_id TEXT REFERENCES delivery_batches(id) ON DELETE SET NULL,
            source_url TEXT NOT NULL DEFAULT '',
            page_url TEXT NOT NULL DEFAULT '',
            source_name TEXT NOT NULL DEFAULT '',
            license TEXT NOT NULL DEFAULT '',
            attribution TEXT NOT NULL DEFAULT '',
            usage_scope TEXT NOT NULL DEFAULT 'internal_research',
            license_verified BOOLEAN NOT NULL DEFAULT false,
            raw_title TEXT NOT NULL DEFAULT '',
            raw_description TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX assets_site_idx ON assets (source_site_id, created_at DESC);
        CREATE INDEX assets_batch_idx ON assets (delivery_batch_id, created_at DESC);
        CREATE INDEX assets_quality_idx ON assets (quality);
        CREATE INDEX assets_sha256_idx ON assets (sha256) WHERE sha256 != '';
        CREATE INDEX assets_pixel_sha256_idx ON assets (pixel_sha256) WHERE pixel_sha256 != '';

        CREATE TABLE asset_hashes (
            sha256 TEXT PRIMARY KEY,
            pixel_sha256 TEXT NOT NULL DEFAULT '',
            first_asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
            first_site_id TEXT NOT NULL DEFAULT '',
            first_source_url TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX asset_hashes_pixel_idx ON asset_hashes (pixel_sha256) WHERE pixel_sha256 != '';

        CREATE TABLE asset_observations (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            site_id TEXT NOT NULL DEFAULT '',
            run_id TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL DEFAULT '',
            image_url TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL,
            asset_id TEXT NOT NULL DEFAULT '',
            first_asset_id TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX asset_observations_site_idx ON asset_observations (site_id, outcome, created_at DESC);

        CREATE TABLE asset_annotations (
            asset_id TEXT PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
            discipline TEXT NOT NULL DEFAULT '待分类',
            subfield TEXT NOT NULL DEFAULT '待分类',
            image_type TEXT NOT NULL DEFAULT '',
            knowledge_point TEXT NOT NULL DEFAULT '待生成',
            description TEXT NOT NULL DEFAULT '',
            image_issue TEXT NOT NULL DEFAULT '',
            review_status TEXT NOT NULL DEFAULT 'pending',
            reviewer TEXT NOT NULL DEFAULT '',
            review_note TEXT NOT NULL DEFAULT '',
            ai_stage_state TEXT NOT NULL DEFAULT 'raw_collected',
            ai_reason TEXT NOT NULL DEFAULT '',
            ai_error TEXT NOT NULL DEFAULT '',
            suggestion_json JSONB,
            audit_target TEXT NOT NULL DEFAULT 'record',
            audit_status TEXT NOT NULL DEFAULT 'pending',
            audit_summary TEXT NOT NULL DEFAULT '',
            audit_issues_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            audit_fix_instruction TEXT NOT NULL DEFAULT '',
            audit_model TEXT NOT NULL DEFAULT '',
            audit_attempts INTEGER NOT NULL DEFAULT 0,
            audited_at TIMESTAMPTZ,
            audited_content_hash TEXT NOT NULL DEFAULT '',
            standard_version INTEGER NOT NULL DEFAULT 1,
            target_context_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            active_job_id TEXT,
            edited_by_human BOOLEAN NOT NULL DEFAULT false,
            reviewed_by_human BOOLEAN NOT NULL DEFAULT false,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX asset_annotations_review_idx ON asset_annotations (review_status, discipline, subfield);
        CREATE INDEX asset_annotations_ai_idx ON asset_annotations (ai_stage_state, audit_status);
        CREATE INDEX asset_annotations_active_job_idx ON asset_annotations (active_job_id) WHERE active_job_id IS NOT NULL;

        CREATE TABLE asset_events (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
            action TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX asset_events_asset_idx ON asset_events (asset_id, id DESC);

        CREATE TABLE model_usage (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            asset_id TEXT NOT NULL DEFAULT '',
            site_id TEXT NOT NULL DEFAULT '',
            stage TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX model_usage_created_idx ON model_usage (created_at DESC);

        CREATE TABLE discovery_jobs (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            discipline TEXT NOT NULL DEFAULT '',
            topic TEXT NOT NULL DEFAULT '',
            target_sites INTEGER NOT NULL DEFAULT 3,
            target_images INTEGER NOT NULL DEFAULT 0,
            prefer_ledger BOOLEAN NOT NULL DEFAULT false,
            auto_collect BOOLEAN NOT NULL DEFAULT true,
            auto_process_ai BOOLEAN NOT NULL DEFAULT false,
            state TEXT NOT NULL DEFAULT 'queued',
            search_rounds INTEGER NOT NULL DEFAULT 0,
            empty_rounds INTEGER NOT NULL DEFAULT 0,
            round_had_candidate BOOLEAN NOT NULL DEFAULT false,
            search_page_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            detail TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE discovery_candidates (
            discovery_id TEXT NOT NULL REFERENCES discovery_jobs(id) ON DELETE CASCADE,
            url TEXT NOT NULL,
            origin_url TEXT NOT NULL DEFAULT '',
            site_id TEXT REFERENCES sites(id) ON DELETE SET NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            detail TEXT NOT NULL DEFAULT '',
            ordinal BIGINT GENERATED BY DEFAULT AS IDENTITY,
            PRIMARY KEY (discovery_id, url)
        );
        CREATE INDEX discovery_candidates_order_idx ON discovery_candidates (discovery_id, ordinal);

        CREATE TABLE source_imports (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            format TEXT NOT NULL,
            content BYTEA,
            job_id TEXT NOT NULL,
            completed BOOLEAN NOT NULL DEFAULT false,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE source_import_rows (
            import_id TEXT NOT NULL REFERENCES source_imports(id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL,
            location TEXT NOT NULL,
            raw TEXT NOT NULL,
            values_json JSONB NOT NULL,
            status TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            site_id TEXT REFERENCES sites(id) ON DELETE SET NULL,
            PRIMARY KEY (import_id, ordinal)
        );
        CREATE INDEX source_import_rows_status_idx ON source_import_rows (import_id, status, ordinal);

        CREATE TABLE ai_batch_jobs (
            id TEXT PRIMARY KEY,
            mode TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            site_id TEXT,
            total INTEGER NOT NULL DEFAULT 0,
            processed INTEGER NOT NULL DEFAULT 0,
            succeeded INTEGER NOT NULL DEFAULT 0,
            unrelated INTEGER NOT NULL DEFAULT 0,
            uncertain INTEGER NOT NULL DEFAULT 0,
            audit_passed INTEGER NOT NULL DEFAULT 0,
            audit_blocked INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            skipped INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            scope TEXT NOT NULL,
            queue TEXT NOT NULL,
            site_id TEXT,
            run_id TEXT,
            asset_id TEXT,
            discovery_id TEXT,
            batch_id TEXT,
            status TEXT NOT NULL DEFAULT 'queued',
            payload JSONB NOT NULL DEFAULT '{}'::jsonb,
            result JSONB,
            total INTEGER NOT NULL DEFAULT 0,
            processed INTEGER NOT NULL DEFAULT 0,
            attempt INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            error_code INTEGER,
            external_call BOOLEAN NOT NULL DEFAULT false,
            lease_until TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE UNIQUE INDEX jobs_active_scope ON jobs (scope) WHERE status IN ('queued','running');
        CREATE INDEX jobs_listing ON jobs (created_at DESC, id);
        CREATE INDEX jobs_stale ON jobs (lease_until) WHERE status='running';

        CREATE TABLE job_outbox (
            job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
            publish_after TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX job_outbox_publish_idx ON job_outbox (publish_after);

        CREATE TABLE v1_migration_receipt (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            source_kind TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            counts JSONB NOT NULL,
            migrated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS v1_migration_receipt, job_outbox, jobs, ai_batch_jobs,
            source_import_rows, source_imports, discovery_candidates, discovery_jobs,
            model_usage, asset_events, asset_annotations, asset_observations, asset_hashes,
            assets, delivery_batches, site_seen_items, collection_run_events, collection_runs,
            site_adapters, site_scope_pages, site_scopes, site_aliases, sites, projects, app_settings CASCADE;
        """
    )
