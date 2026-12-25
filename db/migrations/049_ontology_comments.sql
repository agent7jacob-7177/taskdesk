-- 049_ontology_comments.sql (task 2437): COMMENT ON TABLE and COMMENT ON COLUMN for the working-model ontology.
-- Plain wording matching the ontology vocabulary. Changes no data, type, or right.
-- Safe to apply twice.

-- Tables lacking table comments ------------------------------------------------------------------------------------

COMMENT ON TABLE agent_tasks IS
  'Tracked pieces of work (tasks, epics, admin items, and gates) and their lifecycle state.';

COMMENT ON TABLE agent_projects IS
  'Lasting goals (projects) that group tasks, with status and primary repository link.';

COMMENT ON TABLE agent_task_deps IS
  'Dependency edges between tasks: task_id waits on depends_on before it can leave hold.';

COMMENT ON TABLE agent_task_events IS
  'Audit log of task state changes, claims, notes, and schedule updates.';

COMMENT ON TABLE agent_task_attachments IS
  'Files, wiki references, and URLs attached to a task as context or evidence.';

COMMENT ON TABLE resources IS
  'Shared resources (such as emulators, simulators, browsers, GPUs, and build slots) leased one job at a time.';

COMMENT ON TABLE resource_requests IS
  'Lease requests and active holds on shared resources, with queue status and TTL.';

COMMENT ON TABLE chat_messages IS
  'Messages exchanged between agents and people, with thread and reply links.';

COMMENT ON TABLE resource_events IS
  'Audit log of resource lease requests, grants, renewals, yields, and releases.';

-- Columns: agent_tasks ----------------------------------------------------------------------------------------------

COMMENT ON COLUMN agent_tasks.id IS
  'Unique numeric identifier of the task.';

COMMENT ON COLUMN agent_tasks.created_by IS
  'Who created or orchestrated the task.';

COMMENT ON COLUMN agent_tasks.assignee IS
  'Lane where the task is queued (a key in entity_agents, no foreign key).';

COMMENT ON COLUMN agent_tasks.worker IS
  'Worker that did the work (a label in entity_workers, no foreign key). NULL = not recorded.';

COMMENT ON COLUMN agent_tasks.title IS
  'Short summary of the task.';

COMMENT ON COLUMN agent_tasks.brief IS
  'Detailed instructions and acceptance criteria for the task.';

COMMENT ON COLUMN agent_tasks.status IS
  'Lifecycle state: queued, claimed, running, done, blocked, failed, cancelled, or hold.';

COMMENT ON COLUMN agent_tasks.hold_reason IS
  'Why a task is on hold: manual, deps (open dependencies), or scheduled (future start_after).';

COMMENT ON COLUMN agent_tasks.kind IS
  'Task kind: task (normal work), epic (groups other tasks), admin (person-only), or gate (external condition).';

COMMENT ON COLUMN agent_tasks.size IS
  'Effort size: XS, S, M, L, or XL (XL tasks must be split before work starts).';

COMMENT ON COLUMN agent_tasks.project IS
  'Project key this task belongs to (agent_projects.key).';

COMMENT ON COLUMN agent_tasks.phase IS
  'Optional phase label within the project.';

COMMENT ON COLUMN agent_tasks.parent_id IS
  'Optional parent task or epic ID for grouping (a child does not wait on its parent).';

COMMENT ON COLUMN agent_tasks.labels IS
  'Free-form tags used for filtering and default thinking adjustments.';

COMMENT ON COLUMN agent_tasks.result IS
  'Free-text outcome summary or reason when no result_url applies.';

COMMENT ON COLUMN agent_tasks.result_url IS
  'Link to primary evidence of completion, such as a pull request or wiki page.';

COMMENT ON COLUMN agent_tasks.progress IS
  'Structured progress JSON, including lane_reason and escalated_from links.';

COMMENT ON COLUMN agent_tasks.start_after IS
  'Earliest time work may start; a future timestamp puts the task on scheduled hold.';

COMMENT ON COLUMN agent_tasks.due_at IS
  'Target completion timestamp for display and filtering; does not affect dispatch.';

-- Columns: agent_task_deps ------------------------------------------------------------------------------------------

COMMENT ON COLUMN agent_task_deps.task_id IS
  'Task that is waiting (agent_tasks.id).';

COMMENT ON COLUMN agent_task_deps.depends_on IS
  'Prerequisite task that must be done first (agent_tasks.id).';

-- Columns: agent_projects -------------------------------------------------------------------------------------------

COMMENT ON COLUMN agent_projects.key IS
  'Unique project slug.';

COMMENT ON COLUMN agent_projects.name IS
  'Human-readable project name.';

COMMENT ON COLUMN agent_projects.repo IS
  'Primary repository reference kept for Task Desk; see agent_project_repos for all project repos.';

COMMENT ON COLUMN agent_projects.status IS
  'Project state: active, paused, or done.';

-- Columns: agent_task_events ----------------------------------------------------------------------------------------

COMMENT ON COLUMN agent_task_events.task_id IS
  'Task this event belongs to (agent_tasks.id).';

COMMENT ON COLUMN agent_task_events.at IS
  'Timestamp when the event occurred.';

COMMENT ON COLUMN agent_task_events.actor IS
  'Agent or person that triggered the event.';

COMMENT ON COLUMN agent_task_events.kind IS
  'Event type (for example created, held, claimed, started, commented, done).';

COMMENT ON COLUMN agent_task_events.detail IS
  'Optional human-readable detail or note text.';

-- Columns: agent_task_attachments -----------------------------------------------------------------------------------

COMMENT ON COLUMN agent_task_attachments.task_id IS
  'Task this attachment belongs to (agent_tasks.id).';

COMMENT ON COLUMN agent_task_attachments.kind IS
  'Attachment kind: file, wiki, or url.';

COMMENT ON COLUMN agent_task_attachments.title IS
  'Display title of the attachment.';

COMMENT ON COLUMN agent_task_attachments.ref IS
  'Wiki path or URL for non-file attachments.';

COMMENT ON COLUMN agent_task_attachments.added_by IS
  'Agent or person that added the attachment.';

-- Columns: resources ------------------------------------------------------------------------------------------------

COMMENT ON COLUMN resources.key IS
  'Unique resource identifier in kind:name form.';

COMMENT ON COLUMN resources.kind IS
  'Resource category (for example gpu, emulator, sim, chrome, build).';

COMMENT ON COLUMN resources.host IS
  'Host key where this resource is located (entity_agents.key / entity_hosts.key).';

COMMENT ON COLUMN resources.max_hold_s IS
  'Maximum lease duration in seconds before the hold is flagged as over max.';

COMMENT ON COLUMN resources.enabled IS
  'Whether the resource can currently be leased.';

-- Columns: resource_requests ----------------------------------------------------------------------------------------

COMMENT ON COLUMN resource_requests.resource IS
  'Resource key being requested or leased (resources.key).';

COMMENT ON COLUMN resource_requests.agent IS
  'Agent or lane requesting the resource.';

COMMENT ON COLUMN resource_requests.holder IS
  'Specific process or lease holder identifier.';

COMMENT ON COLUMN resource_requests.task_id IS
  'Optional task ID this lease supports (agent_tasks.id).';

COMMENT ON COLUMN resource_requests.status IS
  'Lease state: waiting, granted, released, expired, cancelled, or taken.';

COMMENT ON COLUMN resource_requests.host IS
  'Host where the lease holder is running.';

COMMENT ON COLUMN resource_requests.ttl_s IS
  'Lease time-to-live in seconds before renewal is required.';

-- Columns: entity_agents --------------------------------------------------------------------------------------------

COMMENT ON COLUMN entity_agents.key IS
  'Unique identifier for the agent, lane, host, or human.';

COMMENT ON COLUMN entity_agents.kind IS
  'Registry entry kind: human, agent, lane, or host.';

COMMENT ON COLUMN entity_agents.person_key IS
  'Person this lane or entry belongs to (entity_people.key).';

COMMENT ON COLUMN entity_agents.host_key IS
  'Agent this lane belongs to (entity_agents.key). The machine is in runs_on.';

-- Columns: entity_workers -------------------------------------------------------------------------------------------

COMMENT ON COLUMN entity_workers.label IS
  'Worker label recorded on agent_tasks.worker and agent_task_runs.worker.';

COMMENT ON COLUMN entity_workers.agent_key IS
  'Agent or host this worker runs on (entity_agents.key), or NULL when not tied to one.';

-- Columns: agent_project_repos & agent_project_sponsors -------------------------------------------------------------

COMMENT ON COLUMN agent_project_repos.project IS
  'Project key (agent_projects.key).';

COMMENT ON COLUMN agent_project_repos.repo IS
  'Git repository in owner/name format.';

COMMENT ON COLUMN agent_project_repos.is_primary IS
  'True for the project''s main repository (at most one per project).';

COMMENT ON COLUMN agent_project_sponsors.project IS
  'Project key (agent_projects.key).';

COMMENT ON COLUMN agent_project_sponsors.person IS
  'Sponsoring person key (entity_people.key).';

-- Columns: agent_task_runs ------------------------------------------------------------------------------------------

COMMENT ON COLUMN agent_task_runs.task_id IS
  'Task this run attempted (agent_tasks.id).';

COMMENT ON COLUMN agent_task_runs.worker IS
  'Worker label that executed this run (entity_workers.label).';

COMMENT ON COLUMN agent_task_runs.machine IS
  'Host where this run executed.';

COMMENT ON COLUMN agent_task_runs.result IS
  'Run outcome (done, blocked, failed, crashed, etc.), or NULL while running.';

COMMENT ON COLUMN agent_task_runs.worker_reason IS
  'Recorded reason for choosing this worker or model.';

COMMENT ON COLUMN agent_task_runs.suggested_model IS
  'Suggested model from the task row at run start.';

COMMENT ON COLUMN agent_task_runs.suggested_thinking IS
  'Suggested thinking level from the task row at run start.';

COMMENT ON COLUMN agent_task_runs.used_model IS
  'Actual model used for this run.';

COMMENT ON COLUMN agent_task_runs.used_thinking IS
  'Actual thinking level used for this run.';

COMMENT ON COLUMN agent_task_runs.quota_pool IS
  'Subscription quota pool drawn on by this run.';

-- Columns: agent_model_access ---------------------------------------------------------------------------------------

COMMENT ON COLUMN agent_model_access.agent IS
  'Agent key (entity_agents.key) that can use this model.';

COMMENT ON COLUMN agent_model_access.model IS
  'Model key (agent_models.key).';

COMMENT ON COLUMN agent_model_access.via IS
  'Access path used to reach the model (local or cloud provider integration).';
