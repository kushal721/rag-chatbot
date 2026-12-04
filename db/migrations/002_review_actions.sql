-- Review decisions over time, for the live report's Review section (FR-20,
-- docs/accuracy-reports.md §2). Append-only: one row per decision, written in the same
-- transaction as the decision itself (app/repo/review.py). Decisions made before this
-- migration are not recorded.

create table review_actions (
  id         bigserial primary key,
  group_id   uuid references question_groups (id) on delete set null,
  action     text not null check (action in ('approved', 'out_of_scope', 'docs_missing')),
  -- Approvals only: true when the admin changed the draft's text before approving.
  edited     boolean,
  created_at timestamptz not null,
  check ((action = 'approved') = (edited is not null))
);

create index review_actions_created_at on review_actions (created_at);
