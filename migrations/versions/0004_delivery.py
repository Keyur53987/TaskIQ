"""Delivery plans, durable processing and authorized Meet intake.
Revision ID: 0004_delivery
Revises: 0003_planning
"""
from alembic import op
import sqlalchemy as sa

revision = '0004_delivery'
down_revision = '0003_planning'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('delivery_plans',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('projects.id',ondelete='CASCADE'),nullable=False),
        sa.Column('meeting_id',sa.String(36),sa.ForeignKey('meetings.id',ondelete='SET NULL'),nullable=True),
        sa.Column('created_by',sa.String(36),sa.ForeignKey('users.id',ondelete='SET NULL'),nullable=True),
        sa.Column('job_actor_id',sa.String(36),sa.ForeignKey('users.id',ondelete='SET NULL'),nullable=True),
        sa.Column('title',sa.String(160),nullable=False),sa.Column('source_text',sa.Text(),nullable=False),
        sa.Column('context',sa.JSON(),nullable=False),sa.Column('data',sa.JSON(),nullable=False),
        sa.Column('status',sa.String(24),nullable=False),sa.Column('stage',sa.String(20),nullable=False),
        sa.Column('version',sa.Integer(),nullable=False),sa.Column('attempt',sa.Integer(),nullable=False),
        sa.Column('lease_until',sa.Integer(),nullable=False),sa.Column('created_at',sa.Integer(),nullable=False),sa.Column('updated_at',sa.Integer(),nullable=False),
        sa.Column('error',sa.String(300),nullable=False),
        sa.Column('published_by',sa.String(36),sa.ForeignKey('users.id',ondelete='SET NULL'),nullable=True),sa.Column('published_version',sa.Integer(),nullable=True),
        sa.CheckConstraint("status IN ('Draft','Queued','Running','Requirements review','Plan review','Failed','Published')",name='plan_status'))
    op.create_index('ix_delivery_plans_project_id','delivery_plans',['project_id'])
    op.create_index('ix_delivery_jobs','delivery_plans',['status','lease_until','created_at'])
    op.create_table('plan_revisions',sa.Column('plan_id',sa.String(36),sa.ForeignKey('delivery_plans.id',ondelete='CASCADE'),primary_key=True),
        sa.Column('version',sa.Integer(),primary_key=True),sa.Column('status',sa.String(24),nullable=False),sa.Column('data',sa.JSON(),nullable=False),
        sa.Column('actor_id',sa.String(36),sa.ForeignKey('users.id',ondelete='SET NULL'),nullable=True),sa.Column('created_at',sa.Integer(),nullable=False))
    op.create_table('meet_connections',sa.Column('workspace_id',sa.String(36),primary_key=True),sa.Column('user_id',sa.String(36),primary_key=True),
        sa.Column('encrypted_token',sa.Text(),nullable=False),sa.Column('generation',sa.String(36),nullable=False),
        sa.ForeignKeyConstraint(['workspace_id','user_id'],['memberships.workspace_id','memberships.user_id'],ondelete='CASCADE'))
    op.create_table('meet_consents',sa.Column('state_hash',sa.String(64),primary_key=True),sa.Column('session_hash',sa.String(64),nullable=False),
        sa.Column('workspace_id',sa.String(36),sa.ForeignKey('workspaces.id',ondelete='CASCADE'),nullable=False),
        sa.Column('user_id',sa.String(36),sa.ForeignKey('users.id',ondelete='CASCADE'),nullable=False),
        sa.Column('nonce',sa.String(64),nullable=False),sa.Column('verifier',sa.String(128),nullable=False),sa.Column('expires_at',sa.Integer(),nullable=False),sa.Column('consumed',sa.Integer(),nullable=False))
    op.create_index('ix_meet_consents_expires_at','meet_consents',['expires_at'])
    op.create_table('meet_mappings',sa.Column('id',sa.String(36),primary_key=True),sa.Column('workspace_id',sa.String(36),nullable=False),sa.Column('user_id',sa.String(36),nullable=False),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('projects.id',ondelete='CASCADE'),nullable=False),sa.Column('meeting_code',sa.String(12),nullable=False),
        sa.Column('title',sa.String(160),nullable=False),sa.Column('active',sa.Integer(),nullable=False),sa.Column('next_sync',sa.Integer(),nullable=False),
        sa.Column('lease_until',sa.Integer(),nullable=False),sa.Column('claim_id',sa.String(36),nullable=False),sa.Column('status',sa.String(24),nullable=False),sa.Column('error',sa.String(300),nullable=False),sa.Column('created_at',sa.Integer(),nullable=False),
        sa.ForeignKeyConstraint(['workspace_id','user_id'],['memberships.workspace_id','memberships.user_id'],ondelete='CASCADE'),
        sa.UniqueConstraint('workspace_id','meeting_code',name='uq_meet_workspace_code'))
    op.create_index('ix_meet_mapping_poll','meet_mappings',['active','next_sync','lease_until'])
    op.create_table('meet_imports',sa.Column('mapping_id',sa.String(36),sa.ForeignKey('meet_mappings.id',ondelete='CASCADE'),primary_key=True),
        sa.Column('transcript_name',sa.String(300),primary_key=True),sa.Column('meeting_id',sa.String(36),sa.ForeignKey('meetings.id',ondelete='CASCADE'),nullable=False),sa.Column('content_hash',sa.String(64),nullable=False))
    with op.batch_alter_table('project_tasks') as batch:
        batch.add_column(sa.Column('delivery_plan_id',sa.String(36),nullable=True))
        batch.add_column(sa.Column('plan_item_key',sa.String(20),nullable=True))
        batch.create_foreign_key('fk_task_delivery_plan','delivery_plans',['delivery_plan_id'],['id'],ondelete='RESTRICT')
        batch.create_unique_constraint('uq_plan_task',['delivery_plan_id','plan_item_key'])


def downgrade():
    with op.batch_alter_table('project_tasks') as batch:
        batch.drop_constraint('uq_plan_task',type_='unique')
        batch.drop_constraint('fk_task_delivery_plan',type_='foreignkey')
        batch.drop_column('plan_item_key')
        batch.drop_column('delivery_plan_id')
    for table in ('meet_imports','meet_mappings','meet_consents','meet_connections','plan_revisions','delivery_plans'):
        op.drop_table(table)
