"""Modelos de datos (compatibles con MariaDB/MySQL y SQLite)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import MEDIUMBLOB, MEDIUMTEXT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

LongText = Text().with_variant(MEDIUMTEXT(), "mysql", "mariadb")
# En MariaDB/MySQL: InnoDB (claves foráneas, transacciones) y utf8mb4 (tildes, ñ, emojis).
TABLE_OPTS = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}


def utcnow() -> datetime:
    """Fechas en UTC sin zona (DATETIME de MySQL no guarda zona)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


# --------------------------------------------------------------------------- estados
class Status:
    PENDIENTE = "pendiente"      # asignada, sin entregar
    ENTREGADA = "entregada"      # solución subida, corrección en cola
    CORRIGIENDO = "corrigiendo"  # la IA está trabajando
    REVISION = "revision"        # corrección lista para que la revise el profesor
    ENVIADA = "enviada"          # corrección enviada al alumno
    ERROR = "error"              # el pipeline falló

    ALL = (PENDIENTE, ENTREGADA, CORRIGIENDO, REVISION, ENVIADA, ERROR)
    IN_PROGRESS = (ENTREGADA, CORRIGIENDO)


STATUS_LABELS = {
    Status.PENDIENTE: "Pendiente",
    Status.ENTREGADA: "Entregada (en cola)",
    Status.CORRIGIENDO: "Corrigiendo",
    Status.REVISION: "Lista para revisar",
    Status.ENVIADA: "Enviada",
    Status.ERROR: "Error",
}

# Lo que ve el alumno: no necesita conocer el detalle interno del pipeline.
STUDENT_STATUS_LABELS = {
    Status.PENDIENTE: "Pendiente de entregar",
    Status.ENTREGADA: "Entregada · en corrección",
    Status.CORRIGIENDO: "Entregada · en corrección",
    Status.REVISION: "Entregada · en corrección",
    Status.ERROR: "Entregada · en corrección",
    Status.ENVIADA: "Corregida",
}


class JobStatus:
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"  # sustituido por otro trabajo antes de empezar
    STALE = "stale"          # terminó, pero la entrega ya había cambiado: resultado descartado


JOB_STATUS_LABELS = {
    JobStatus.QUEUED: "En cola",
    JobStatus.RUNNING: "En curso",
    JobStatus.DONE: "Completado",
    JobStatus.FAILED: "Fallido",
    JobStatus.CANCELLED: "Cancelado",
    JobStatus.STALE: "Descartado",
}


# --------------------------------------------------------------------------- tablas
class User(Base):
    __tablename__ = "corr_users"
    __table_args__ = TABLE_OPTS

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(16), default="student")  # admin | student
    full_name: Mapped[str] = mapped_column(String(150), default="")
    email: Mapped[str] = mapped_column(String(254), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Se incrementa al cambiar la contraseña o desactivar: invalida las sesiones abiertas.
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    submissions: Mapped[list[Submission]] = relationship(
        back_populates="student", cascade="all, delete-orphan", passive_deletes=True
    )

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def display_name(self) -> str:
        return self.full_name or self.username


class Task(Base):
    __tablename__ = "corr_tasks"
    __table_args__ = TABLE_OPTS

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    subject: Mapped[str | None] = mapped_column(String(120), nullable=True)
    statement_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    statement_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    due_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    submissions: Mapped[list[Submission]] = relationship(
        back_populates="task", cascade="all, delete-orphan", passive_deletes=True
    )


class Submission(Base):
    """Una tarea asignada a un alumno (la «entrega»)."""

    __tablename__ = "corr_submissions"
    __table_args__ = (UniqueConstraint("task_id", "student_id", name="uq_corr_submission_task_student"), TABLE_OPTS)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("corr_tasks.id", ondelete="CASCADE"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("corr_users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default=Status.PENDIENTE, index=True)

    solution_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    solution_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    solution_uploaded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    upload_count: Mapped[int] = mapped_column(Integer, default=0)

    correction_pdf_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    correction_tex_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    failed_tex_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    correction_source: Mapped[str | None] = mapped_column(String(10), nullable=True)  # ia | manual | tex
    correction_ready_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    correction_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Cada trabajo encolado incrementa la versión; un resultado con versión antigua se descarta.
    job_version: Mapped[int] = mapped_column(Integer, default=0)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    task: Mapped[Task] = relationship(back_populates="submissions")
    student: Mapped[User] = relationship(back_populates="submissions")
    jobs: Mapped[list[CorrectionJob]] = relationship(
        back_populates="submission",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CorrectionJob.id.desc()",
    )

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def student_status_label(self) -> str:
        return STUDENT_STATUS_LABELS.get(self.status, self.status)

    @property
    def is_late(self) -> bool:
        due = self.task.due_date if self.task else None
        return bool(due and self.solution_uploaded_at and self.solution_uploaded_at > due)

    @property
    def can_resubmit(self) -> bool:
        return self.status != Status.ENVIADA


class CorrectionJob(Base):
    """Cola de trabajos en base de datos (sin Redis)."""

    __tablename__ = "corr_jobs"
    __table_args__ = TABLE_OPTS

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("corr_submissions.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16), default="generate")  # generate | compile
    status: Mapped[str] = mapped_column(String(16), default=JobStatus.QUEUED, index=True)
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    tex_key: Mapped[str | None] = mapped_column(String(300), nullable=True)  # .tex subido por el profesor
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    log: Mapped[str | None] = mapped_column(LongText, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    submission: Mapped[Submission] = relationship(back_populates="jobs")

    @property
    def status_label(self) -> str:
        return JOB_STATUS_LABELS.get(self.status, self.status)

    @property
    def kind_label(self) -> str:
        return {"generate": "Corrección IA", "compile": "Compilar .tex"}.get(self.kind, self.kind)


# --------------------------------------------------------------------------- archivos en la base de datos
# Los PDF se guardan troceados (1 MB por fila) para no chocar con max_allowed_packet de MariaDB.
ChunkBlob = LargeBinary().with_variant(MEDIUMBLOB(), "mysql", "mariadb")


class StoredFile(Base):
    __tablename__ = "corr_files"
    __table_args__ = (UniqueConstraint("bucket", "key", name="uq_corr_files_bucket_key"), TABLE_OPTS)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bucket: Mapped[str] = mapped_column(String(40))
    key: Mapped[str] = mapped_column(String(300))
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    chunks: Mapped[list[FileChunk]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="FileChunk.seq"
    )


class FileChunk(Base):
    __tablename__ = "corr_file_chunks"
    __table_args__ = TABLE_OPTS

    file_id: Mapped[int] = mapped_column(ForeignKey("corr_files.id", ondelete="CASCADE"), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    data: Mapped[bytes] = mapped_column(ChunkBlob)
