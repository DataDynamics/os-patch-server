"""서버, 토큰, 패키지, 감사 로그"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade():
    op.create_table(
        "hosts",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("machine_id", sa.Text, nullable=False, unique=True),
        sa.Column("hostname", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("ip_address", sa.Text),
        sa.Column("os_id", sa.Text, nullable=False),
        sa.Column("os_version", sa.Text, nullable=False),
        sa.Column("arch", sa.Text, nullable=False),
        sa.Column("kernel", sa.Text),
        sa.Column("boot_id", sa.Text),
        sa.Column("agent_version", sa.Text, nullable=False),
        sa.Column("reboot_required", sa.Boolean),
        sa.Column("reboot_reason", sa.Text),
        sa.Column("repos", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("enrolled_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", TS),
        sa.Column("inventory_at", TS),
        sa.Column("inventory_requested_at", TS),
        sa.CheckConstraint("status IN ('pending', 'approved', 'retired')", name="ck_hosts_status"),
    )
    op.create_table(
        "host_tokens",
        sa.Column("token_hash", sa.Text, primary_key=True),
        sa.Column("host_id", sa.Uuid, sa.ForeignKey("hosts.id"), nullable=False),
        sa.Column("issued_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("revoked_at", TS),
    )
    op.create_index(
        "uq_host_tokens_active", "host_tokens", ["host_id"], unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "host_packages",
        sa.Column("host_id", sa.Uuid, sa.ForeignKey("hosts.id"), primary_key=True),
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("epoch", sa.Integer, primary_key=True),
        sa.Column("version", sa.Text, primary_key=True),
        sa.Column("release", sa.Text, primary_key=True),
        sa.Column("arch", sa.Text, primary_key=True),
    )
    op.create_index("ix_host_packages_name", "host_packages", ["name"])
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("target", sa.Text, nullable=False),
        sa.Column("detail", postgresql.JSONB, nullable=False),
        sa.Column("source_ip", sa.Text),
    )
    op.execute("""
        CREATE FUNCTION ospatch_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER audit_logs_append_only
        BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_logs
        FOR EACH STATEMENT EXECUTE FUNCTION ospatch_append_only()
    """)


def downgrade():
    raise NotImplementedError("이력 보존을 위해 downgrade는 지원하지 않습니다")
