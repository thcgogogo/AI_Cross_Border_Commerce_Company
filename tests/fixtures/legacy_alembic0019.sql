-- SQLite schema produced by `alembic upgrade head` at 0019_cash_position
-- (pre open-source cleanup). Schema only, no rows. Used by test_migration_0020.

CREATE TABLE alembic_version (
	version_num VARCHAR(32) NOT NULL, 
	CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);
CREATE TABLE companies (
	id INTEGER NOT NULL, 
	account_email VARCHAR(320) NOT NULL, 
	company_name VARCHAR(255), 
	industry VARCHAR(255), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE accounts (
	id VARCHAR(32) NOT NULL, 
	email VARCHAR(320), 
	phone VARCHAR(32), 
	name VARCHAR(255), 
	company VARCHAR(255), 
	password_hash VARCHAR(255), 
	key_hash VARCHAR(64), 
	key_prefix VARCHAR(32), 
	key_last4 VARCHAR(8), 
	models_json TEXT, 
	balance_yuan NUMERIC(12, 2), 
	spent_yuan NUMERIC(12, 2) NOT NULL, 
	requests INTEGER NOT NULL, 
	usage_json TEXT, 
	status VARCHAR(9) NOT NULL, 
	rpm_limit INTEGER NOT NULL, 
	daily_cap_yuan NUMERIC(12, 2), 
	session_token VARCHAR(32), 
	report_credits INTEGER DEFAULT '0' NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE devices (
	id VARCHAR(32) NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	name VARCHAR(128), 
	platform VARCHAR(32), 
	token_hash VARCHAR(64), 
	pairing_code_hash VARCHAR(64), 
	pairing_expires_at DATETIME, 
	status VARCHAR(7) NOT NULL, 
	last_seen_at DATETIME, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE agent_catalog (
	id INTEGER NOT NULL, 
	agent_id VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	name_cn VARCHAR(128), 
	manifest_json TEXT, 
	content_hash VARCHAR(71), 
	published BOOLEAN DEFAULT '1' NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_agent_catalog_agent_version UNIQUE (agent_id, version)
);
CREATE TABLE agent_install (
	id INTEGER NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	agent_id VARCHAR(64) NOT NULL, 
	pinned_version INTEGER, 
	active BOOLEAN DEFAULT '1' NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_agent_install_account_agent UNIQUE (account_id, agent_id)
);
CREATE TABLE scheduler_heartbeat (
	id INTEGER NOT NULL, 
	name VARCHAR(64) NOT NULL, 
	beat_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (name)
);
CREATE TABLE phone_codes (
	id INTEGER NOT NULL, 
	phone VARCHAR(32) NOT NULL, 
	code_hash VARCHAR(64) NOT NULL, 
	purpose VARCHAR(6) NOT NULL, 
	attempts INTEGER NOT NULL, 
	consumed BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	expires_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE audit_log (
	id INTEGER NOT NULL, 
	account_id VARCHAR(32), 
	action VARCHAR(15) NOT NULL, 
	ip VARCHAR(64), 
	detail VARCHAR(255), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE platform_spend (
	id INTEGER NOT NULL, 
	hour_bucket VARCHAR(13) NOT NULL, 
	provider VARCHAR(32) NOT NULL, 
	account_id VARCHAR(32), 
	yuan NUMERIC(12, 4) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE platform_breaker (
	id INTEGER NOT NULL, 
	name VARCHAR(64) NOT NULL, 
	tripped BOOLEAN NOT NULL, 
	scope VARCHAR(16), 
	reason VARCHAR(255), 
	tripped_at DATETIME, 
	cleared_at DATETIME, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (name)
);
CREATE TABLE orders (
	id INTEGER NOT NULL, 
	order_no VARCHAR(64) NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	type VARCHAR(13) NOT NULL, 
	plan_code VARCHAR(16), 
	amount_yuan NUMERIC(12, 2) NOT NULL, 
	provider VARCHAR(32) NOT NULL, 
	provider_txn_id VARCHAR(128), 
	status VARCHAR(8) NOT NULL, 
	subject VARCHAR(255), 
	refunded_yuan NUMERIC(12, 2) NOT NULL, 
	created_at DATETIME NOT NULL, 
	paid_at DATETIME, 
	PRIMARY KEY (id)
);
CREATE TABLE subscriptions (
	id INTEGER NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	plan_code VARCHAR(16) NOT NULL, 
	status VARCHAR(8) NOT NULL, 
	current_period_start DATETIME NOT NULL, 
	current_period_end DATETIME NOT NULL, 
	cancel_at_period_end BOOLEAN NOT NULL, 
	renewal_order_no VARCHAR(64), 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE recon_reports (
	id INTEGER NOT NULL, 
	provider VARCHAR(32) NOT NULL, 
	bill_date VARCHAR(10) NOT NULL, 
	bill_rows INTEGER NOT NULL, 
	matched INTEGER NOT NULL, 
	mismatch_count INTEGER NOT NULL, 
	mismatches_json TEXT, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_recon_provider_date UNIQUE (provider, bill_date)
);
CREATE TABLE onboarding_events (
	id INTEGER NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	step INTEGER NOT NULL, 
	event VARCHAR(9) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE support_requests (
	id INTEGER NOT NULL, 
	account_id VARCHAR(32), 
	email VARCHAR(320), 
	message TEXT NOT NULL, 
	page VARCHAR(64), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE changelog_seen (
	id INTEGER NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	last_seen VARCHAR(64), 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE lifecycle_events (
	id INTEGER NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	kind VARCHAR(10) NOT NULL, 
	detail VARCHAR(255), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE events (
	id INTEGER NOT NULL, 
	created_at DATETIME NOT NULL, 
	name VARCHAR(15) NOT NULL, 
	account_id VARCHAR(32), 
	anon_id VARCHAR(64), 
	path VARCHAR(255), 
	ip_hash VARCHAR(64), 
	props TEXT, 
	PRIMARY KEY (id)
);
CREATE TABLE fusion_conversations (
	id INTEGER NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	title VARCHAR(255), 
	status VARCHAR(16) DEFAULT 'active' NOT NULL, 
	model_tier VARCHAR(16), 
	is_pinned BOOLEAN DEFAULT '0' NOT NULL, 
	system_prompt TEXT, 
	message_count INTEGER DEFAULT '0' NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	last_message_at DATETIME, 
	PRIMARY KEY (id)
);
CREATE TABLE anon_fusion_usage (
	anon_id VARCHAR(64) NOT NULL, 
	used INTEGER DEFAULT '0' NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (anon_id)
);
CREATE TABLE mi_intel_pool (
	id INTEGER NOT NULL, 
	period_label VARCHAR(32) NOT NULL, 
	status VARCHAR(16) DEFAULT 'ready' NOT NULL, 
	query_plan_version VARCHAR(32), 
	items_json TEXT, 
	collected_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_mi_pool_period UNIQUE (period_label)
);
CREATE TABLE runs (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	goal_text TEXT, 
	started_at DATETIME NOT NULL, 
	finished_at DATETIME, 
	status VARCHAR(14) NOT NULL, 
	kind VARCHAR(32) DEFAULT 'report' NOT NULL, 
	credit_funded BOOLEAN DEFAULT '0' NOT NULL, 
	total_cost_yuan FLOAT, 
	report_path VARCHAR(255), 
	origin VARCHAR(16) DEFAULT 'cloud' NOT NULL, 
	device_id VARCHAR(32), 
	PRIMARY KEY (id), 
	FOREIGN KEY(company_id) REFERENCES companies (id)
);
CREATE TABLE company_profile (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	profile_json TEXT, 
	PRIMARY KEY (id), 
	FOREIGN KEY(company_id) REFERENCES companies (id)
);
CREATE TABLE glossary (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	term VARCHAR(255) NOT NULL, 
	definition TEXT, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_glossary_company_term UNIQUE (company_id, term), 
	FOREIGN KEY(company_id) REFERENCES companies (id)
);
CREATE TABLE report_preferences (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	instruction TEXT, 
	active BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(company_id) REFERENCES companies (id)
);
CREATE TABLE scheduled_jobs (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	name_cn VARCHAR(255) NOT NULL, 
	cron_expr VARCHAR(128) NOT NULL, 
	industry_override VARCHAR(64), 
	goal_template TEXT, 
	engine_kind VARCHAR(32), 
	source_mode VARCHAR(13) NOT NULL, 
	fixed_file_paths TEXT, 
	delivery_channels TEXT, 
	budget_cny FLOAT, 
	active BOOLEAN NOT NULL, 
	last_run_at DATETIME, 
	last_status VARCHAR(64), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(company_id) REFERENCES companies (id)
);
CREATE TABLE fapiao_requests (
	id INTEGER NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	order_id INTEGER NOT NULL, 
	title VARCHAR(255) NOT NULL, 
	tax_no VARCHAR(32) NOT NULL, 
	email VARCHAR(320), 
	status VARCHAR(9) NOT NULL, 
	note VARCHAR(255), 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(order_id) REFERENCES orders (id)
);
CREATE TABLE fusion_messages (
	id INTEGER NOT NULL, 
	conversation_id INTEGER NOT NULL, 
	message_index INTEGER NOT NULL, 
	role VARCHAR(16) NOT NULL, 
	content TEXT, 
	answers_json TEXT, 
	fused_by VARCHAR(64), 
	fused_by_label VARCHAR(128), 
	fused_note TEXT, 
	models_used VARCHAR(255), 
	input_tokens INTEGER, 
	output_tokens INTEGER, 
	cost_yuan NUMERIC(12, 6), 
	status VARCHAR(16) DEFAULT 'ok' NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(conversation_id) REFERENCES fusion_conversations (id)
);
CREATE TABLE fusion_attachments (
	id INTEGER NOT NULL, 
	conversation_id INTEGER NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	message_index INTEGER, 
	filename VARCHAR(255) NOT NULL, 
	media_type VARCHAR(100), 
	kind VARCHAR(16) DEFAULT 'document' NOT NULL, 
	file_size INTEGER NOT NULL, 
	content_hash VARCHAR(64), 
	char_count INTEGER NOT NULL, 
	stored_path VARCHAR(512), 
	parsed_text TEXT, 
	status VARCHAR(16) DEFAULT 'ready' NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(conversation_id) REFERENCES fusion_conversations (id)
);
CREATE TABLE mi_watchlists (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	platforms TEXT, 
	markets TEXT, 
	category VARCHAR(128), 
	competitors TEXT, 
	keywords TEXT, 
	active BOOLEAN DEFAULT '1' NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_mi_watchlist_company UNIQUE (company_id), 
	FOREIGN KEY(company_id) REFERENCES companies (id)
);
CREATE TABLE cash_position_settings (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	assumptions TEXT, 
	manual_inputs TEXT, 
	prefs TEXT, 
	active BOOLEAN DEFAULT '0' NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_cash_settings_company UNIQUE (company_id), 
	FOREIGN KEY(company_id) REFERENCES companies (id)
);
CREATE TABLE metrics (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER NOT NULL, 
	period_label VARCHAR(64), 
	period_start DATE, 
	period_end DATE, 
	metric_name VARCHAR(128), 
	metric_name_cn VARCHAR(128), 
	value FLOAT, 
	unit VARCHAR(32), 
	dimension VARCHAR(128), 
	source_file VARCHAR(255), 
	source_sheet VARCHAR(255), 
	source_detail VARCHAR(255), 
	PRIMARY KEY (id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE deliveries (
	id INTEGER NOT NULL, 
	job_id INTEGER, 
	run_id INTEGER, 
	channel VARCHAR(32) NOT NULL, 
	status VARCHAR(7) NOT NULL, 
	error TEXT, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(job_id) REFERENCES scheduled_jobs (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE feedback (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER, 
	section_title VARCHAR(255), 
	vote VARCHAR(4) NOT NULL, 
	comment TEXT, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE agent_run (
	id INTEGER NOT NULL, 
	run_id INTEGER, 
	device_id VARCHAR(32), 
	account_id VARCHAR(32), 
	agent_catalog_id INTEGER, 
	agent_id VARCHAR(64), 
	manifest_hash VARCHAR(71), 
	status VARCHAR(9) NOT NULL, 
	cost_yuan NUMERIC(12, 4) NOT NULL, 
	report_summary TEXT, 
	report_sha256 VARCHAR(64), 
	report_bytes INTEGER, 
	deliverable_kind VARCHAR(32), 
	started_at DATETIME NOT NULL, 
	finished_at DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id), 
	FOREIGN KEY(agent_catalog_id) REFERENCES agent_catalog (id)
);
CREATE TABLE settlement_reports (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER NOT NULL, 
	account_id VARCHAR(32), 
	platform VARCHAR(32), 
	period_label VARCHAR(64), 
	summary_json TEXT, 
	bridge_ok BOOLEAN DEFAULT '1' NOT NULL, 
	unexplained_amount NUMERIC(12, 2) DEFAULT '0' NOT NULL, 
	unexplained_count INTEGER DEFAULT '0' NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_settlement_report_company_run UNIQUE (company_id, run_id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE settlement_exceptions (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER NOT NULL, 
	layer VARCHAR(16), 
	bucket VARCHAR(24), 
	cause VARCHAR(48), 
	amount NUMERIC(12, 2) DEFAULT '0' NOT NULL, 
	platform_ref VARCHAR(128), 
	bank_ref VARCHAR(128), 
	ledger_ref VARCHAR(128), 
	status VARCHAR(16) DEFAULT 'open' NOT NULL, 
	user_label VARCHAR(48), 
	detail_json TEXT, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE ar_reports (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER NOT NULL, 
	account_id VARCHAR(32), 
	format_key VARCHAR(32), 
	period_label VARCHAR(64), 
	summary_json TEXT, 
	bridge_ok BOOLEAN DEFAULT '1' NOT NULL, 
	total_outstanding NUMERIC(12, 2) DEFAULT '0' NOT NULL, 
	overdue_total NUMERIC(12, 2) DEFAULT '0' NOT NULL, 
	dso NUMERIC(10, 1), 
	suspect_count INTEGER DEFAULT '0' NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_ar_report_company_run UNIQUE (company_id, run_id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE ar_flags (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER NOT NULL, 
	layer VARCHAR(16), 
	bucket VARCHAR(24), 
	grade VARCHAR(8), 
	cause VARCHAR(48), 
	suspect_reasons VARCHAR(255), 
	amount NUMERIC(12, 2) DEFAULT '0' NOT NULL, 
	customer_ref VARCHAR(128), 
	invoice_ref VARCHAR(128), 
	status VARCHAR(16) DEFAULT 'open' NOT NULL, 
	user_label VARCHAR(48), 
	detail_json TEXT, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE crossborder_reports (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER NOT NULL, 
	account_id VARCHAR(32), 
	engine_kind VARCHAR(32) NOT NULL, 
	period_label VARCHAR(64), 
	summary_json TEXT, 
	bridge_ok BOOLEAN DEFAULT '1' NOT NULL, 
	exception_count INTEGER DEFAULT '0' NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_crossborder_report_company_run UNIQUE (company_id, run_id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE crossborder_flags (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER NOT NULL, 
	engine_kind VARCHAR(32) NOT NULL, 
	ref VARCHAR(128), 
	cause VARCHAR(64), 
	severity VARCHAR(8), 
	amount NUMERIC(14, 2) DEFAULT '0' NOT NULL, 
	detail TEXT, 
	status VARCHAR(16) DEFAULT 'open' NOT NULL, 
	user_label VARCHAR(48), 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE dunning_messages (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER, 
	account_id VARCHAR(32), 
	customer_key VARCHAR(128) NOT NULL, 
	invoice_key VARCHAR(128), 
	tier VARCHAR(16) NOT NULL, 
	channel VARCHAR(16), 
	grade VARCHAR(8), 
	state VARCHAR(16) DEFAULT 'draft' NOT NULL, 
	days_overdue_at_draft INTEGER DEFAULT '0' NOT NULL, 
	amount_at_draft NUMERIC(12, 2) DEFAULT '0' NOT NULL, 
	facts_json TEXT, 
	draft_body TEXT, 
	edited_body TEXT, 
	audit_warning TEXT, 
	drafted_at DATETIME NOT NULL, 
	approved_at DATETIME, 
	sent_at DATETIME, 
	delivery_id INTEGER, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE mi_reports (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER NOT NULL, 
	account_id VARCHAR(32), 
	period_label VARCHAR(32), 
	summary_json TEXT, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_mi_report_company_run UNIQUE (company_id, run_id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE cash_position_reports (
	id INTEGER NOT NULL, 
	company_id INTEGER NOT NULL, 
	run_id INTEGER NOT NULL, 
	account_id VARCHAR(32), 
	period_label VARCHAR(32), 
	summary_json TEXT, 
	bridge_ok BOOLEAN DEFAULT '1' NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_cash_report_company_run UNIQUE (company_id, run_id), 
	FOREIGN KEY(company_id) REFERENCES companies (id), 
	FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE UNIQUE INDEX ix_companies_account_email ON companies (account_email);
CREATE UNIQUE INDEX ix_accounts_email ON accounts (email);
CREATE INDEX ix_accounts_key_hash ON accounts (key_hash);
CREATE INDEX ix_devices_token_hash ON devices (token_hash);
CREATE INDEX ix_devices_account_id ON devices (account_id);
CREATE INDEX ix_agent_catalog_content_hash ON agent_catalog (content_hash);
CREATE INDEX ix_agent_catalog_agent_id ON agent_catalog (agent_id);
CREATE INDEX ix_agent_install_account_id ON agent_install (account_id);
CREATE INDEX ix_agent_install_agent_id ON agent_install (agent_id);
CREATE INDEX ix_phone_codes_phone ON phone_codes (phone);
CREATE INDEX ix_phone_codes_created_at ON phone_codes (created_at);
CREATE INDEX ix_audit_log_created_at ON audit_log (created_at);
CREATE INDEX ix_audit_log_action ON audit_log (action);
CREATE INDEX ix_audit_log_account_id ON audit_log (account_id);
CREATE INDEX ix_platform_spend_account_id ON platform_spend (account_id);
CREATE INDEX ix_platform_spend_hour_bucket ON platform_spend (hour_bucket);
CREATE INDEX ix_platform_spend_provider ON platform_spend (provider);
CREATE INDEX ix_platform_spend_created_at ON platform_spend (created_at);
CREATE INDEX ix_orders_status ON orders (status);
CREATE INDEX ix_orders_created_at ON orders (created_at);
CREATE INDEX ix_orders_paid_at ON orders (paid_at);
CREATE UNIQUE INDEX ix_orders_order_no ON orders (order_no);
CREATE INDEX ix_orders_account_id ON orders (account_id);
CREATE UNIQUE INDEX ix_subscriptions_account_id ON subscriptions (account_id);
CREATE INDEX ix_onboarding_events_account_id ON onboarding_events (account_id);
CREATE INDEX ix_onboarding_events_step ON onboarding_events (step);
CREATE INDEX ix_onboarding_events_created_at ON onboarding_events (created_at);
CREATE INDEX ix_support_requests_account_id ON support_requests (account_id);
CREATE INDEX ix_support_requests_created_at ON support_requests (created_at);
CREATE UNIQUE INDEX ix_changelog_seen_account_id ON changelog_seen (account_id);
CREATE INDEX ix_lifecycle_events_account_id ON lifecycle_events (account_id);
CREATE INDEX ix_lifecycle_events_kind ON lifecycle_events (kind);
CREATE INDEX ix_events_name ON events (name);
CREATE INDEX ix_events_anon_id ON events (anon_id);
CREATE INDEX ix_events_name_created ON events (name, created_at);
CREATE INDEX ix_events_created_at ON events (created_at);
CREATE INDEX ix_events_account_id ON events (account_id);
CREATE INDEX ix_fusion_conversations_last_message_at ON fusion_conversations (last_message_at);
CREATE INDEX ix_fusion_conversations_account_id ON fusion_conversations (account_id);
CREATE INDEX ix_mi_intel_pool_period_label ON mi_intel_pool (period_label);
CREATE INDEX ix_runs_company_id ON runs (company_id);
CREATE INDEX ix_runs_device_id ON runs (device_id);
CREATE UNIQUE INDEX ix_company_profile_company_id ON company_profile (company_id);
CREATE INDEX ix_glossary_company_id ON glossary (company_id);
CREATE INDEX ix_report_preferences_company_id ON report_preferences (company_id);
CREATE INDEX ix_scheduled_jobs_company_id ON scheduled_jobs (company_id);
CREATE INDEX ix_fapiao_requests_account_id ON fapiao_requests (account_id);
CREATE INDEX ix_fapiao_requests_order_id ON fapiao_requests (order_id);
CREATE INDEX ix_fapiao_requests_status ON fapiao_requests (status);
CREATE INDEX ix_fusion_messages_convo_index ON fusion_messages (conversation_id, message_index);
CREATE INDEX ix_fusion_messages_conversation_id ON fusion_messages (conversation_id);
CREATE INDEX ix_fusion_attachments_conversation_id ON fusion_attachments (conversation_id);
CREATE INDEX ix_fusion_attachments_account_id ON fusion_attachments (account_id);
CREATE INDEX ix_mi_watchlists_company_id ON mi_watchlists (company_id);
CREATE INDEX ix_cash_position_settings_company_id ON cash_position_settings (company_id);
CREATE INDEX ix_metrics_company_id ON metrics (company_id);
CREATE INDEX ix_metrics_run_id ON metrics (run_id);
CREATE INDEX ix_deliveries_run_id ON deliveries (run_id);
CREATE INDEX ix_deliveries_job_id ON deliveries (job_id);
CREATE INDEX ix_feedback_run_id ON feedback (run_id);
CREATE INDEX ix_feedback_company_id ON feedback (company_id);
CREATE INDEX ix_agent_run_agent_id ON agent_run (agent_id);
CREATE INDEX ix_agent_run_agent_catalog_id ON agent_run (agent_catalog_id);
CREATE INDEX ix_agent_run_run_id ON agent_run (run_id);
CREATE INDEX ix_agent_run_device_id ON agent_run (device_id);
CREATE INDEX ix_agent_run_account_id ON agent_run (account_id);
CREATE INDEX ix_settlement_reports_account_id ON settlement_reports (account_id);
CREATE INDEX ix_settlement_reports_company_id ON settlement_reports (company_id);
CREATE INDEX ix_settlement_reports_run_id ON settlement_reports (run_id);
CREATE INDEX ix_settlement_exceptions_run_id ON settlement_exceptions (run_id);
CREATE INDEX ix_settlement_exceptions_company_id ON settlement_exceptions (company_id);
CREATE INDEX ix_ar_reports_run_id ON ar_reports (run_id);
CREATE INDEX ix_ar_reports_account_id ON ar_reports (account_id);
CREATE INDEX ix_ar_reports_company_id ON ar_reports (company_id);
CREATE INDEX ix_ar_flags_run_id ON ar_flags (run_id);
CREATE INDEX ix_ar_flags_company_id ON ar_flags (company_id);
CREATE INDEX ix_crossborder_reports_company_id ON crossborder_reports (company_id);
CREATE INDEX ix_crossborder_reports_run_id ON crossborder_reports (run_id);
CREATE INDEX ix_crossborder_reports_engine_kind ON crossborder_reports (engine_kind);
CREATE INDEX ix_crossborder_reports_account_id ON crossborder_reports (account_id);
CREATE INDEX ix_crossborder_flags_run_id ON crossborder_flags (run_id);
CREATE INDEX ix_crossborder_flags_company_id ON crossborder_flags (company_id);
CREATE INDEX ix_crossborder_flags_engine_kind ON crossborder_flags (engine_kind);
CREATE INDEX ix_dunning_messages_sent_at ON dunning_messages (sent_at);
CREATE INDEX ix_dunning_messages_account_id ON dunning_messages (account_id);
CREATE INDEX ix_dunning_messages_run_id ON dunning_messages (run_id);
CREATE INDEX ix_dunning_messages_customer_key ON dunning_messages (customer_key);
CREATE INDEX ix_dunning_messages_company_id ON dunning_messages (company_id);
CREATE INDEX ix_dunning_company_customer_tier_sent ON dunning_messages (company_id, customer_key, tier, sent_at);
CREATE INDEX ix_mi_reports_run_id ON mi_reports (run_id);
CREATE INDEX ix_mi_reports_company_id ON mi_reports (company_id);
CREATE INDEX ix_mi_reports_account_id ON mi_reports (account_id);
CREATE INDEX ix_cash_position_reports_account_id ON cash_position_reports (account_id);
CREATE INDEX ix_cash_position_reports_run_id ON cash_position_reports (run_id);
CREATE INDEX ix_cash_position_reports_company_id ON cash_position_reports (company_id);
DELETE FROM alembic_version;
INSERT INTO alembic_version (version_num) VALUES ('0019_cash_position');
