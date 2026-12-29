CREATE TABLE users(id INT IDENTITY PRIMARY KEY, name NVARCHAR(100) NOT NULL, email NVARCHAR(100) NOT NULL UNIQUE,
 password NVARCHAR(255) NOT NULL, role VARCHAR(10) NOT NULL CHECK(role IN('student','admin')), active INT NOT NULL DEFAULT 1)
GO
CREATE TABLE courses(id INT IDENTITY PRIMARY KEY, code NVARCHAR(20) NOT NULL UNIQUE, name NVARCHAR(100) NOT NULL)
GO
CREATE TABLE enrollments(id INT IDENTITY PRIMARY KEY, student_id INT NOT NULL REFERENCES users(id), course_id INT NOT NULL REFERENCES courses(id),
 status VARCHAR(10) NOT NULL DEFAULT 'pending', UNIQUE(student_id,course_id))
GO
CREATE TABLE results(id INT IDENTITY PRIMARY KEY, student_id INT NOT NULL REFERENCES users(id), course_id INT NOT NULL REFERENCES courses(id),
 grade VARCHAR(2) NOT NULL CHECK(grade IN('A','A-','B+','B','B-','C+','C','C-','D','F')), semester NVARCHAR(20) NOT NULL,
 status VARCHAR(10) NOT NULL DEFAULT 'draft', UNIQUE(student_id,course_id,semester))
GO
CREATE TABLE questions(id INT IDENTITY PRIMARY KEY, course_id INT NOT NULL REFERENCES courses(id), question NVARCHAR(MAX) NOT NULL,
 model_answer NVARCHAR(MAX) NOT NULL, keywords NVARCHAR(500))
GO
CREATE TABLE submissions(id INT IDENTITY PRIMARY KEY, student_id INT NOT NULL REFERENCES users(id), question_id INT NOT NULL REFERENCES questions(id),
 answer NVARCHAR(MAX) NOT NULL, score INT NOT NULL CHECK(score BETWEEN 0 AND 100), status VARCHAR(10) NOT NULL DEFAULT 'pending')
GO
CREATE TABLE feedback(id INT IDENTITY PRIMARY KEY, student_id INT NOT NULL REFERENCES users(id), message NVARCHAR(1000) NOT NULL, reply NVARCHAR(1000))
GO
CREATE TABLE audit_logs(id INT IDENTITY PRIMARY KEY, action NVARCHAR(300) NOT NULL, created_at DATETIME DEFAULT SYSDATETIME())
GO
CREATE FUNCTION dbo.fn_points(@g VARCHAR(2)) RETURNS FLOAT AS BEGIN
 RETURN CASE @g WHEN 'A' THEN 4.0 WHEN 'A-' THEN 3.7 WHEN 'B+' THEN 3.3 WHEN 'B' THEN 3.0 WHEN 'B-' THEN 2.7
 WHEN 'C+' THEN 2.3 WHEN 'C' THEN 2.0 WHEN 'C-' THEN 1.7 WHEN 'D' THEN 1.0 ELSE 0 END END
GO
CREATE VIEW vw_transcript AS SELECT r.id, r.student_id, c.code, c.name AS course, r.semester, r.grade, dbo.fn_points(r.grade) AS points
 FROM results r JOIN courses c ON c.id=r.course_id WHERE r.status='published'
GO
CREATE VIEW vw_course_report AS SELECT c.code, c.name AS course, COUNT(r.id) AS results, ROUND(AVG(dbo.fn_points(r.grade)),2) AS avg_points,
 SUM(CASE WHEN r.grade='F' THEN 1 ELSE 0 END) AS failed FROM courses c LEFT JOIN results r ON r.course_id=c.id GROUP BY c.code, c.name
GO
CREATE TRIGGER trg_results_audit ON results AFTER INSERT, UPDATE, DELETE AS BEGIN
 INSERT INTO audit_logs(action) SELECT CONCAT('Result ', id, ' saved: ', grade, ' (', status, ')') FROM inserted;
 INSERT INTO audit_logs(action) SELECT CONCAT('Result ', id, ' deleted') FROM deleted WHERE id NOT IN (SELECT id FROM inserted);
END
GO
CREATE PROCEDURE sp_publish_result @id INT AS UPDATE results SET status='published' WHERE id=@id
