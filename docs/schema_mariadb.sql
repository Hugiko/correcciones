-- Esquema de referencia para MariaDB/MySQL.
-- NO hace falta ejecutarlo: la aplicación crea estas tablas sola al arrancar.
-- Úsalo solo si prefieres crearlas a mano (p. ej. desde phpMyAdmin).

CREATE TABLE tasks (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	title VARCHAR(200) NOT NULL, 
	description TEXT, 
	subject VARCHAR(120), 
	statement_key VARCHAR(300), 
	statement_filename VARCHAR(255), 
	due_date DATETIME, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
)ENGINE=InnoDB CHARSET=utf8mb4 COLLATE utf8mb4_unicode_ci;


CREATE TABLE users (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	username VARCHAR(64) NOT NULL, 
	password_hash VARCHAR(128) NOT NULL, 
	`role` VARCHAR(16) NOT NULL, 
	full_name VARCHAR(150) NOT NULL, 
	email VARCHAR(254) NOT NULL, 
	active BOOL NOT NULL, 
	session_version INTEGER NOT NULL, 
	created_at DATETIME NOT NULL, 
	last_login_at DATETIME, 
	PRIMARY KEY (id)
)ENGINE=InnoDB CHARSET=utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE UNIQUE INDEX ix_users_username ON users (username);

CREATE TABLE submissions (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	task_id INTEGER NOT NULL, 
	student_id INTEGER NOT NULL, 
	status VARCHAR(20) NOT NULL, 
	solution_key VARCHAR(300), 
	solution_filename VARCHAR(255), 
	solution_uploaded_at DATETIME, 
	upload_count INTEGER NOT NULL, 
	correction_pdf_key VARCHAR(300), 
	correction_tex_key VARCHAR(300), 
	failed_tex_key VARCHAR(300), 
	correction_source VARCHAR(10), 
	correction_ready_at DATETIME, 
	error_message TEXT, 
	job_version INTEGER NOT NULL, 
	sent_at DATETIME, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_submission_task_student UNIQUE (task_id, student_id), 
	FOREIGN KEY(task_id) REFERENCES tasks (id) ON DELETE CASCADE, 
	FOREIGN KEY(student_id) REFERENCES users (id) ON DELETE CASCADE
)ENGINE=InnoDB CHARSET=utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE INDEX ix_submissions_status ON submissions (status);
CREATE INDEX ix_submissions_student_id ON submissions (student_id);
CREATE INDEX ix_submissions_task_id ON submissions (task_id);

CREATE TABLE correction_jobs (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	submission_id INTEGER NOT NULL, 
	version INTEGER NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	instructions TEXT, 
	tex_key VARCHAR(300), 
	attempts INTEGER NOT NULL, 
	log MEDIUMTEXT, 
	error TEXT, 
	created_at DATETIME NOT NULL, 
	started_at DATETIME, 
	finished_at DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(submission_id) REFERENCES submissions (id) ON DELETE CASCADE
)ENGINE=InnoDB CHARSET=utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE INDEX ix_correction_jobs_status ON correction_jobs (status);
CREATE INDEX ix_correction_jobs_submission_id ON correction_jobs (submission_id);
