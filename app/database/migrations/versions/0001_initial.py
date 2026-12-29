"""Начальная схема. Бюджет хранится в копейках, количество в миллионных долях."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "app_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_app_settings_singleton")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_settings")),
    )
    op.create_table(
        "search_profiles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("portals", sa.JSON(), nullable=False),
        sa.Column("keywords", sa.JSON(), nullable=False),
        sa.Column("stop_words", sa.JSON(), nullable=False),
        sa.Column("regions", sa.JSON(), nullable=False),
        sa.Column("procedures", sa.JSON(), nullable=False),
        sa.Column("statuses", sa.JSON(), nullable=False),
        sa.Column("min_budget", sa.Integer(), nullable=True),
        sa.Column("max_budget", sa.Integer(), nullable=True),
        sa.Column("buyers_only", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("length(trim(name)) > 0", name=op.f("ck_search_profiles_name")),
        sa.CheckConstraint("min_budget <= max_budget", name=op.f("ck_search_profiles_range")),
        sa.CheckConstraint(
            "min_budget >= 0 AND max_budget >= 0", name=op.f("ck_search_profiles_positive")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_search_profiles")),
        sa.UniqueConstraint("name", name=op.f("uq_search_profiles_name")),
    )
    op.create_table(
        "tenders",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "portal",
            sa.Enum("gias", "goszakupki", name="portal", native_enum=False, create_constraint=True),
            nullable=False,
        ),
        sa.Column("external_id", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("buyer_name", sa.String(), nullable=False),
        sa.Column("buyer_unp", sa.String(), nullable=True),
        sa.Column("contacts", sa.String(), nullable=True),
        sa.Column("region", sa.String(), nullable=True),
        sa.Column("procedure", sa.String(), nullable=True),
        sa.Column("portal_status", sa.String(), nullable=False),
        sa.Column("budget_byn", sa.Integer(), nullable=True),
        sa.Column("bidder_count", sa.Integer(), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("submission_deadline", sa.DateTime(), nullable=True),
        sa.Column("auction_at", sa.DateTime(), nullable=True),
        sa.Column("clarification_deadline", sa.DateTime(), nullable=True),
        sa.Column("source_updated_at", sa.DateTime(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column(
            "workflow",
            sa.Enum(
                "new",
                "in_progress",
                "submitted",
                "archived",
                name="workflow",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("notes", sa.String(), nullable=True),
        sa.Column("summary", sa.String(), nullable=True),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("recommendation", sa.String(), nullable=True),
        sa.Column("folder_path", sa.String(), nullable=True),
        sa.Column("zip_path", sa.String(), nullable=True),
        sa.Column("processed_revision", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "buyer_unp IS NULL OR (length(buyer_unp) = 9 AND buyer_unp NOT GLOB '*[^0-9A-ZА-ЯЁ]*')",
            name=op.f("ck_tenders_unp_format"),
        ),
        sa.CheckConstraint("bidder_count >= 0", name=op.f("ck_tenders_bidders")),
        sa.CheckConstraint("budget_byn >= 0", name=op.f("ck_tenders_budget")),
        sa.CheckConstraint("length(trim(external_id)) > 0", name=op.f("ck_tenders_external_id")),
        sa.CheckConstraint("score BETWEEN 1 AND 100", name=op.f("ck_tenders_score")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenders")),
        sa.UniqueConstraint("portal", "external_id", name=op.f("uq_tenders_portal")),
    )
    with op.batch_alter_table("tenders", schema=None) as batch_op:
        batch_op.create_index("ix_feed", ["workflow", "submission_deadline"], unique=False)
        batch_op.create_index(batch_op.f("ix_tenders_auction_at"), ["auction_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_tenders_buyer_unp"), ["buyer_unp"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_tenders_clarification_deadline"),
            ["clarification_deadline"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tenders_portal_status"), ["portal_status"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_tenders_submission_deadline"), ["submission_deadline"], unique=False
        )

    op.create_table(
        "buyer_watchlist",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("buyer_unp", sa.String(), nullable=True),
        sa.Column("buyer_name", sa.String(), nullable=True),
        sa.Column("priority", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "buyer_unp IS NOT NULL OR length(trim(coalesce(buyer_name, ''))) > 0",
            name=op.f("ck_buyer_watchlist_identity"),
        ),
        sa.CheckConstraint(
            "buyer_unp IS NULL OR (length(buyer_unp) = 9 AND buyer_unp NOT GLOB '*[^0-9A-ZА-ЯЁ]*')",
            name=op.f("ck_buyer_watchlist_unp_format"),
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["search_profiles.id"],
            name=op.f("fk_buyer_watchlist_profile_id_search_profiles"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_buyer_watchlist")),
        sa.UniqueConstraint("profile_id", "buyer_unp", name=op.f("uq_buyer_watchlist_profile_id")),
    )
    with op.batch_alter_table("buyer_watchlist", schema=None) as batch_op:
        batch_op.create_index(
            "ix_unique_buyer_by_name",
            ["profile_id", "buyer_name"],
            unique=True,
            sqlite_where=sa.text("buyer_unp IS NULL"),
        )

    op.create_table(
        "log_entries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column(
            "level",
            sa.Enum(
                "debug",
                "info",
                "warning",
                "error",
                name="loglevel",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("component", sa.String(), nullable=False),
        sa.Column("message", sa.String(), nullable=False),
        sa.Column("tender_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tender_id"],
            ["tenders.id"],
            name=op.f("fk_log_entries_tender_id_tenders"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_log_entries")),
    )
    with op.batch_alter_table("log_entries", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_log_entries_created_at"), ["created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_log_entries_tender_id"), ["tender_id"], unique=False)

    op.create_table(
        "lot_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tender_id", sa.Integer(), nullable=False),
        sa.Column("lot_number", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=True),
        sa.Column("unit", sa.String(), nullable=True),
        sa.Column("okrb_code", sa.String(), nullable=True),
        sa.Column("budget_byn", sa.Integer(), nullable=True),
        sa.Column("delivery_place", sa.String(), nullable=True),
        sa.Column("delivery_terms", sa.String(), nullable=True),
        sa.Column("requirements", sa.JSON(none_as_null=True), nullable=True),
        sa.CheckConstraint("budget_byn >= 0", name=op.f("ck_lot_items_budget")),
        sa.CheckConstraint("position > 0", name=op.f("ck_lot_items_position")),
        sa.CheckConstraint("quantity >= 0", name=op.f("ck_lot_items_quantity")),
        sa.ForeignKeyConstraint(
            ["tender_id"],
            ["tenders.id"],
            name=op.f("fk_lot_items_tender_id_tenders"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lot_items")),
        sa.UniqueConstraint(
            "tender_id", "lot_number", "position", name=op.f("uq_lot_items_tender_id")
        ),
    )
    with op.batch_alter_table("lot_items", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_lot_items_okrb_code"), ["okrb_code"], unique=False)

    op.create_table(
        "tender_documents",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tender_id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("source_version", sa.String(), nullable=True),
        sa.Column(
            "state",
            sa.Enum(
                "pending",
                "downloaded",
                "failed",
                name="downloadstate",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("local_path", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.String(), nullable=True),
        sa.Column("downloaded_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("extracted_text", sa.String(), nullable=True),
        sa.Column("analysis", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'",
            name=op.f("ck_tender_documents_hash"),
        ),
        sa.CheckConstraint(
            "state != 'downloaded' OR (local_path IS NOT NULL AND sha256 IS NOT NULL AND downloaded_at IS NOT NULL AND size_bytes IS NOT NULL)",
            name=op.f("ck_tender_documents_downloaded"),
        ),
        sa.CheckConstraint("size_bytes >= 0", name=op.f("ck_tender_documents_size")),
        sa.ForeignKeyConstraint(
            ["tender_id"],
            ["tenders.id"],
            name=op.f("fk_tender_documents_tender_id_tenders"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tender_documents")),
        sa.UniqueConstraint("tender_id", "source_id", name=op.f("uq_tender_documents_tender_id")),
    )
    with op.batch_alter_table("tender_documents", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_tender_documents_sha256"), ["sha256"], unique=False)

    op.create_table(
        "tender_matches",
        sa.Column("tender_id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("matched_at", sa.DateTime(), nullable=False),
        sa.Column("notified_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["search_profiles.id"],
            name=op.f("fk_tender_matches_profile_id_search_profiles"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tender_id"],
            ["tenders.id"],
            name=op.f("fk_tender_matches_tender_id_tenders"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tender_id", "profile_id", name=op.f("pk_tender_matches")),
    )
    with op.batch_alter_table("tender_matches", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_tender_matches_profile_id"), ["profile_id"], unique=False
        )

    op.create_table(
        "tender_revisions",
        sa.Column("tender_id", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tender_id"],
            ["tenders.id"],
            name=op.f("fk_tender_revisions_tender_id_tenders"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tender_id", "revision", name=op.f("pk_tender_revisions")),
    )


def downgrade() -> None:
    op.drop_table("tender_revisions")
    with op.batch_alter_table("tender_matches", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tender_matches_profile_id"))

    op.drop_table("tender_matches")
    with op.batch_alter_table("tender_documents", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tender_documents_sha256"))

    op.drop_table("tender_documents")
    with op.batch_alter_table("lot_items", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_lot_items_okrb_code"))

    op.drop_table("lot_items")
    with op.batch_alter_table("log_entries", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_log_entries_tender_id"))
        batch_op.drop_index(batch_op.f("ix_log_entries_created_at"))

    op.drop_table("log_entries")
    with op.batch_alter_table("buyer_watchlist", schema=None) as batch_op:
        batch_op.drop_index("ix_unique_buyer_by_name", sqlite_where=sa.text("buyer_unp IS NULL"))

    op.drop_table("buyer_watchlist")
    with op.batch_alter_table("tenders", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tenders_submission_deadline"))
        batch_op.drop_index(batch_op.f("ix_tenders_portal_status"))
        batch_op.drop_index(batch_op.f("ix_tenders_clarification_deadline"))
        batch_op.drop_index(batch_op.f("ix_tenders_buyer_unp"))
        batch_op.drop_index(batch_op.f("ix_tenders_auction_at"))
        batch_op.drop_index("ix_feed")

    op.drop_table("tenders")
    op.drop_table("search_profiles")
    op.drop_table("app_settings")
