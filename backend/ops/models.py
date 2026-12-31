import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models


class Person(AbstractUser):
    department = models.CharField(max_length=30, blank=True)
    role = models.CharField(max_length=12, default="member")
    push_mobile = models.CharField(max_length=16, blank=True, default="")
    last_overdue_reminder_on = models.DateField(null=True, editable=False)

    @property
    def effective_role(self):
        # Former business admin/leader accounts keep their identity until explicitly re-granted.
        if self.role == "leader" or (self.role == "admin" and self.username != "admin"):
            return "member"
        return self.role


class ProjectGroup(models.Model):
    name = models.CharField(max_length=60, unique=True)
    kind = models.CharField(max_length=12, default="standard", editable=False)
    order = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["order", "id"]


class Versioned(models.Model):
    version = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True


class AvailableProjects(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class Project(Versioned):
    objects = AvailableProjects()
    all_objects = models.Manager()
    deleted_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    event_system_ids = models.JSONField(default=list, blank=True)
    name = models.CharField(max_length=40)
    group = models.ForeignKey(
        ProjectGroup, null=True, blank=True, on_delete=models.PROTECT
    )
    reporter = models.ForeignKey(
        Person, on_delete=models.PROTECT, related_name="reported"
    )
    followers = models.ManyToManyField(Person, related_name="followed")
    status = models.CharField(max_length=12, default="active")
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    risk = models.TextField(blank=True)
    sprint_active = models.BooleanField(default=False, db_default=False)
    sprint_target_date = models.DateField(null=True, blank=True)
    sprint_scope = models.JSONField(default=dict, blank=True, null=True)

    def involves(self, user):
        return self.reporter_id == user.pk or self.followers.filter(pk=user.pk).exists()


class Incident(models.Model):
    jira_key = models.CharField(max_length=100, unique=True)
    # Returned by the source. system_ids below records the queries that matched.
    system = models.CharField(max_length=200, blank=True, default="", db_default="")
    system_ids = models.JSONField(default=list)
    reason = models.TextField()
    affected_service = models.TextField(blank=True)
    handle_process = models.TextField(blank=True)
    level = models.CharField(max_length=100, blank=True)
    reason_type = models.CharField(max_length=100, blank=True)
    detail_url = models.URLField(max_length=2048, blank=True)
    occurred_at = models.DateTimeField(null=True)


class ProjectEvent(Versioned):
    incident = models.ForeignKey(Incident, null=True, on_delete=models.PROTECT)
    occurred_at = models.DateTimeField(null=True, blank=True, db_index=True)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="events")
    title = models.CharField(max_length=100)
    description = models.TextField()
    recorder = models.ForeignKey(Person, null=True, on_delete=models.PROTECT)
    detail_url = models.URLField(max_length=2048, blank=True, default="https://www.baidu.com/")
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def system(self):
        return self.incident.system if self.incident_id else ""

    class Meta:
        ordering = ["-updated_at", "-pk"]
        constraints = [models.UniqueConstraint(fields=["project", "incident"], name="one_project_incident")]


class EventRemediation(Versioned):
    incident = models.OneToOneField(Incident, null=True, on_delete=models.PROTECT, related_name="remediation")
    manual_event = models.OneToOneField(ProjectEvent, null=True, on_delete=models.PROTECT, related_name="private_remediation")
    owner = models.ForeignKey(Person, null=True, on_delete=models.PROTECT)
    recovered_at = models.DateTimeField(null=True)
    short_plan = models.TextField(blank=True)
    long_plan = models.TextField(blank=True)
    report_stage = models.CharField(max_length=24, default="draft", db_default="draft")
    report_data = models.JSONField(default=dict, blank=True, null=True)
    quality_review = models.JSONField(default=dict, blank=True, null=True)
    sre_group_review = models.JSONField(default=dict, blank=True, null=True)
    report_published_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=(models.Q(incident__isnull=False, manual_event__isnull=True)
                       | models.Q(incident__isnull=True, manual_event__isnull=False)),
            name="omt_remediation_one_source",
        )]


class RemediationTask(Versioned):
    remediation = models.ForeignKey(EventRemediation, on_delete=models.CASCADE, related_name="tasks")
    plan = models.CharField(max_length=5)
    title = models.CharField(max_length=200)
    assignee = models.ForeignKey(Person, on_delete=models.PROTECT)
    priority = models.CharField(max_length=8, default="medium")
    due_date = models.DateField(null=True, db_index=True)
    block_reason = models.CharField(max_length=200, blank=True)
    done = models.BooleanField(default=False)


class RemediationDay(models.Model):
    # Keep earlier weeks discoverable after later edits, including deleted tasks.
    remediation = models.ForeignKey(EventRemediation, on_delete=models.CASCADE, related_name="activity_days")
    day = models.DateField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["day", "remediation"], name="omt_remediation_day")]


class Milestone(Versioned):
    deleted = models.BooleanField(default=False)
    project = models.ForeignKey(
        Project, on_delete=models.PROTECT, related_name="milestones"
    )
    title = models.CharField(max_length=30)
    description = models.TextField(blank=True)
    assignee = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.PROTECT
    )
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    order = models.PositiveIntegerField(default=0)


WORK_FIELDS = ("progress", "outcome", "impact", "next_steps")


class Todo(Versioned):
    work_notes = models.JSONField(null=True, blank=True)
    milestone = models.ForeignKey(
        Milestone, on_delete=models.PROTECT, related_name="todos"
    )
    title = models.CharField(max_length=60)
    description = models.TextField(blank=True)
    assignee = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="tasks")
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True, db_index=True)
    priority = models.CharField(max_length=8, default="medium")
    status = models.CharField(max_length=8, default="open", db_index=True)
    block_reason = models.CharField(max_length=200, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    deleted = models.BooleanField(default=False)
    link_label = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    jira_key = models.CharField(max_length=100, unique=True, null=True, blank=True)
    jira_gateway = models.BooleanField(default=False)
    jira_assignee_account = models.CharField(max_length=150, blank=True)
    jira_assignee_name = models.CharField(max_length=255, blank=True)
    jira_status = models.CharField(max_length=100, blank=True)
    jira_baseline = models.JSONField(default=dict)
    sync_state = models.CharField(max_length=12, default="unlinked")
    sync_error = models.CharField(max_length=300, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["completed_at"], name="omt_todo_completed"),
            models.Index(fields=["created_at"], name="omt_todo_created"),
        ]


class AvailableMeetings(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(deletion__isnull=True)


class Meeting(Versioned):
    objects = AvailableMeetings()
    title = models.CharField(max_length=100)
    kind = models.CharField(max_length=6)
    start_date = models.DateField()
    end_date = models.DateField()
    scheduled_at = models.DateTimeField(null=True, blank=True)
    place = models.CharField(max_length=100, blank=True)
    host = models.ForeignKey(Person, on_delete=models.PROTECT)
    attendees = models.ManyToManyField(Person, related_name="meetings")
    status = models.CharField(max_length=8, default="draft")
    agenda = models.JSONField(default=list)
    excluded_ids = models.JSONField(default=list)
    current_project_id = models.PositiveBigIntegerField(null=True)
    snapshot = models.JSONField(null=True)
    ended_at = models.DateTimeField(null=True)
    voided_at = models.DateTimeField(null=True, blank=True)


class MeetingDeletion(models.Model):
    meeting = models.OneToOneField(Meeting, primary_key=True, on_delete=models.PROTECT, related_name="deletion")
    deleted_at = models.DateTimeField(auto_now_add=True)


class MinutesRevision(models.Model):
    meeting = models.ForeignKey(Meeting, on_delete=models.PROTECT, related_name="minutes_revisions")
    edition = models.CharField(max_length=12)
    revision = models.PositiveIntegerField()
    sections = models.JSONField()
    editor = models.ForeignKey(Person, null=True, on_delete=models.PROTECT)
    at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["meeting", "edition", "revision"], name="unique_meeting_minutes_revision"),
        ]


class Report(Versioned):
    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    kind = models.CharField(max_length=6)
    start_date = models.DateField()
    end_date = models.DateField()
    progress = models.TextField(blank=True)
    plans = models.TextField(null=True, blank=True)
    risk = models.TextField(blank=True)
    submitted = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "kind", "start_date", "end_date"],
                name="one_report_per_project_period",
            )
        ]


class ProjectSummary(Versioned):
    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    start_date = models.DateField()
    end_date = models.DateField()
    progress = models.TextField(blank=True)
    plans = models.TextField(null=True, blank=True)
    risk = models.TextField(blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "start_date", "end_date"],
                                              name="one_summary_per_project_range")]


class ProjectNote(Versioned):
    favorites = models.ManyToManyField(Person, related_name="favorite_notes", blank=True)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="notes")
    title = models.CharField(max_length=80)
    category = models.CharField(max_length=24, default="other")
    content = models.TextField()
    pinned = models.BooleanField(default=False)
    author = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="authored_notes")
    updated_by = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.PROTECT, related_name="updated_notes"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-pinned", "-updated_at", "-pk"]


class ProjectNoteMetadata(models.Model):
    note = models.OneToOneField(ProjectNote, primary_key=True, on_delete=models.CASCADE, related_name="metadata")
    tags = models.JSONField(default=list, blank=True)
    event_ids = models.JSONField(default=list, blank=True)
    remediation_ids = models.JSONField(default=list, blank=True)
    jira_keys = models.JSONField(default=list, blank=True)


class ProjectNoteAttachment(models.Model):
    note = models.ForeignKey(ProjectNote, on_delete=models.CASCADE, related_name="attachments")
    filename = models.CharField(max_length=200)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    is_image = models.BooleanField(default=False)
    storage_key = models.CharField(max_length=200, unique=True)
    uploader = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="uploaded_note_attachments")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]


class SummaryPushRule(Versioned):
    name = models.CharField(max_length=80)
    group_id = models.CharField(max_length=100)
    kind = models.CharField(max_length=20, default="summary")
    lookback_days = models.PositiveSmallIntegerField(default=7)
    include_remediation = models.BooleanField(default=True)
    project_group_ids = models.JSONField(default=list, blank=True)
    message = models.CharField(max_length=500)
    enabled = models.BooleanField(default=True)
    weekdays = models.JSONField()
    time = models.TimeField()
    next_run_at = models.DateTimeField(null=True, db_index=True)
    deleted = models.BooleanField(default=False)


class SummaryPushRun(models.Model):
    rule = models.ForeignKey(SummaryPushRule, on_delete=models.PROTECT)
    dispatch_key = models.CharField(max_length=48)
    rule_name = models.CharField(max_length=80)
    group_id = models.CharField(max_length=100)
    source = models.CharField(max_length=12)
    operator = models.CharField(max_length=150, blank=True)
    status = models.CharField(max_length=12)
    detail = models.CharField(max_length=200, blank=True)
    project_count = models.PositiveIntegerField(default=0)
    recipient_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["rule", "dispatch_key"], name="one_summary_push_dispatch")]


class CopiedReport(Versioned):
    meeting = models.ForeignKey(Meeting, on_delete=models.PROTECT)
    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    progress = models.TextField(blank=True)
    plans = models.TextField(null=True, blank=True)
    risk = models.TextField(blank=True)
    submitted = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["meeting", "project"], name="one_copied_meeting_report")]


class TodoImportReceipt(models.Model):
    token = models.UUIDField(unique=True)
    actor = models.ForeignKey(Person, on_delete=models.PROTECT)
    created = models.PositiveIntegerField()


class Conclusion(models.Model):
    meeting = models.ForeignKey(Meeting, on_delete=models.PROTECT)
    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    text = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["meeting", "project"], name="one_meeting_conclusion"
            )
        ]


class Audit(models.Model):
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)
    result = models.CharField(max_length=12, default="success")
    at = models.DateTimeField(auto_now_add=True)
    actor = models.CharField(max_length=150)
    action = models.CharField(max_length=50)
    object_type = models.CharField(max_length=50)
    object_id = models.CharField(max_length=150)


class JiraJob(models.Model):
    todo = models.ForeignKey(Todo, on_delete=models.PROTECT)
    action = models.CharField(max_length=12)
    state = models.CharField(max_length=12, default="queued", db_index=True)
    payload = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)
    detail = models.CharField(max_length=300, blank=True)
    verify_only = models.BooleanField(default=False)
    claim = models.UUIDField(null=True)


class RemediationJira(models.Model):
    """One durable create request for a task, including across shared event projects."""
    action = "create"
    task = models.OneToOneField(RemediationTask, on_delete=models.PROTECT, related_name="jira")
    link_label = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    jira_gateway = models.BooleanField()
    payload = models.JSONField()
    state = models.CharField(max_length=12, default="queued", db_index=True)
    claim = models.UUIDField(null=True)
    verify_only = models.BooleanField(default=False)
    detail = models.CharField(max_length=300, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    jira_key = models.CharField(max_length=100, unique=True, null=True)
    jira_status = models.CharField(max_length=100, blank=True)
    jira_assignee_account = models.CharField(max_length=150, blank=True)
    jira_assignee_name = models.CharField(max_length=255, blank=True)


class WorkHistory(models.Model):
    """Keep business facts even after a source record or an event link is removed."""

    kind = models.CharField(max_length=12)
    record_id = models.PositiveBigIntegerField()
    at = models.DateTimeField()
    project_id = models.PositiveBigIntegerField(null=True)
    person_id = models.PositiveBigIntegerField(null=True)
    snapshot = models.JSONField()

    class Meta:
        indexes = [
            models.Index(fields=["kind", "record_id", "at"], name="omt_work_record_time"),
            models.Index(fields=["project_id", "kind", "at"], name="omt_work_project_time"),
            models.Index(fields=["person_id", "kind", "at"], name="omt_work_person_time"),
        ]


class QuarterlySummary(Versioned):
    owner = models.ForeignKey(Person, null=True, on_delete=models.PROTECT)
    project = models.ForeignKey(Project, null=True, on_delete=models.PROTECT)
    year = models.PositiveSmallIntegerField()
    quarter = models.PositiveSmallIntegerField()
    style = models.CharField(max_length=8, default="compact")
    changes = models.JSONField(default=dict)
    final = models.BooleanField(default=False)
    edition = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(owner__isnull=False, project__isnull=True)
                           | models.Q(owner__isnull=True, project__isnull=False)),
                name="omt_quarter_single_scope",
            ),
            models.UniqueConstraint(fields=["owner", "year", "quarter"], name="omt_quarter_owner"),
            models.UniqueConstraint(fields=["project", "year", "quarter"], name="omt_quarter_project"),
        ]


class QuarterlyEdition(models.Model):
    summary = models.ForeignKey(QuarterlySummary, on_delete=models.PROTECT, related_name="editions")
    edition = models.PositiveIntegerField()
    at = models.DateTimeField(auto_now_add=True)
    editor = models.ForeignKey(Person, on_delete=models.PROTECT)
    document = models.JSONField()
    evidence = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["summary", "edition"], name="omt_quarter_edition"),
        ]


class WritingPolicy(Versioned):
    enabled_scenes = models.JSONField(default=list)
    schedules = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)


class WritingReport(Versioned):
    owner = models.ForeignKey(Person, on_delete=models.PROTECT, db_constraint=False, db_index=False)
    project = models.ForeignKey(Project, null=True, on_delete=models.PROTECT, db_constraint=False, db_index=False)
    request_id = models.CharField(max_length=128)
    request_hash = models.CharField(max_length=64)
    scope = models.CharField(max_length=12)
    scene = models.CharField(max_length=24)
    status = models.CharField(max_length=12, default="draft")
    document = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "request_id"], name="omt_writing_request"),
        ]
        indexes = [
            models.Index(fields=["owner", "updated_at"], name="omt_writing_history"),
            models.Index(fields=["project"], name="omt_writing_project"),
        ]


class RuntimeStatus(models.Model):
    key = models.CharField(max_length=40, primary_key=True)
    last_run_at = models.DateTimeField()
    last_success_at = models.DateTimeField(null=True)
    last_failure_at = models.DateTimeField(null=True)
    last_error = models.CharField(max_length=160, blank=True)
    result = models.CharField(max_length=16)
    counts = models.JSONField(default=dict)


class ConclusionLink(models.Model):
    conclusion = models.ForeignKey(Conclusion, on_delete=models.CASCADE, related_name="links")
    # Remediation tasks can be physically deleted. Preserve the original execution reference.
    source = models.CharField(max_length=5)
    task_id = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["conclusion", "source", "task_id"], name="omt_conclusion_task"),
        ]
