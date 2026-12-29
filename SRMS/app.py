import os, re, sys, secrets, logging
from functools import wraps
from flask import Flask, request, session, redirect, url_for, render_template, flash, abort
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.security import generate_password_hash, check_password_hash
import nltk
from nltk.stem import PorterStemmer
from sklearn.feature_extraction.text import TfidfVectorizer, ENGLISH_STOP_WORDS
from sklearn.metrics.pairwise import cosine_similarity
from dotenv import load_dotenv
from google import genai

load_dotenv()  # Load settings from the local .env file

SERVER = os.getenv("SQL_SERVER", r"DESKTOP-L7SHLPF\SQLEXPRESS")
DB_URL = os.getenv("DB_URL", f"mssql+pyodbc://{SERVER}/srms_db?driver=ODBC+Driver+17+for+SQL+Server&trusted_connection=yes")
engine = create_engine(DB_URL)
app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)
GRADES = ['A','A-','B+','B','B-','C+','C','C-','D','F']

def q(sql, **p):
    with engine.begin() as c:
        r = c.execute(text(sql), p)
        return [dict(x) for x in r.mappings()] if r.returns_rows else r.rowcount

def log(msg): q("INSERT INTO audit_logs(action) VALUES(:a)", a=msg)
def me(): return session['user']['id']
def F(name, label, type='text', value='', options=None): return dict(name=name, label=label, type=type, value=value, options=options)
def Form(title, button, fields, **hidden): return dict(title=title, button=button, fields=fields, hidden=hidden)
def Table(title, rows, *actions): return dict(title=title, rows=rows, actions=actions)
def page(title, forms=(), tables=(), stats=()): return render_template('page.html', title=title, forms=forms, tables=tables, stats=stats)
def options(sql, **p): return [(r['id'], r['label']) for r in q(sql, **p)]
def count(table, where='1=1', **p): return q(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", **p)[0]['n']

def route(path, role=None):
    """GET shows the page, POST runs the action; role limits access."""
    def deco(fn):
        @wraps(fn)
        def view():
            if role:
                u = session.get('user')
                if not u or not q("SELECT id FROM users WHERE id=:i AND active=1", i=u['id']):
                    session.clear(); return redirect('/login')
                if u['role'] != role: abort(403)
            if request.method == 'POST' and request.form.get('csrf') != session.get('csrf'): abort(400)
            try:
                out = fn()
                if out is None:
                    return redirect(request.full_path)
                return out
            except (SQLAlchemyError, ValueError, KeyError) as e:
                app.logger.error(e)
                flash('Could not save. Check for duplicate, invalid or linked records.')
                return redirect(request.path)
        app.add_url_rule(path, fn.__name__, view, methods=['GET','POST'])
        return view
    return deco

@app.context_processor
def inject():
    session.setdefault('csrf', secrets.token_hex(16))
    return dict(user=session.get('user'), csrf=session['csrf'])

def new_user(name, email, password, role):
    if not name.strip() or not re.match(r"[^@\s]+@[^@\s]+\.\w+$", email) or len(password) < 8:
        raise ValueError('invalid user')
    q("INSERT INTO users(name,email,password,role) VALUES(:n,:e,:p,:r)", n=name.strip(), e=email.lower().strip(), p=generate_password_hash(password), r=role)
    log(f"Account created: {email}")

USER_FIELDS = lambda: [F('name','Full name'), F('email','Email','email'), F('password','Password (8+ characters)','password')]

@route('/')
def home():
    u = session.get('user')
    return redirect('/login' if not u else f"/{u['role']}")

@route('/login')
def login():
    if request.method == 'POST':
        f = request.form
        r = q("SELECT * FROM users WHERE email=:e AND active=1", e=f['email'].lower().strip())
        if r and check_password_hash(r[0]['password'], f['password']):
            session.clear(); session['user'] = {k: r[0][k] for k in ('id','name','role')}
            return redirect('/')
        flash('Wrong email or password')
        return
    return page('Login', [Form('Sign in','Login', USER_FIELDS()[1:])])

@route('/register')
def register():
    if request.method == 'POST':
        f = request.form
        new_user(f['name'], f['email'], f['password'], 'student')
        flash('Account created. Please login.'); return redirect('/login')
    return page('Register', [Form('Create student account','Register', USER_FIELDS())])

@app.post('/logout')
def logout():
    session.clear(); return redirect('/login')

# ---------- Student modules ----------
@route('/student','student')
def dashboard():
    g = q("SELECT ROUND(AVG(points),2) AS g FROM vw_transcript WHERE student_id=:s", s=me())[0]['g']
    return page('Student Dashboard', stats=[('Courses', count('enrollments',"student_id=:s AND status='approved'", s=me())), ('GPA (unweighted)', g or '-'), ('Answers', count('submissions','student_id=:s', s=me()))])

@route('/student/profile','student')
def profile():
    if request.method == 'POST':
        f = request.form
        if not f['name'].strip() or (f['password'] and len(f['password']) < 8): raise ValueError
        q("UPDATE users SET name=:n WHERE id=:i", n=f['name'].strip(), i=me())
        if f['password']: q("UPDATE users SET password=:p WHERE id=:i", p=generate_password_hash(f['password']), i=me())
        session['user'] = {**session['user'], 'name': f['name'].strip()}
        flash('Profile updated'); return
    u = q("SELECT name,email FROM users WHERE id=:i", i=me())[0]
    return page('My Profile', [Form(u['email'],'Update',[F('name','Full name',value=u['name']), F('password','New password (optional)','password')])])

@route('/student/courses','student')
def courses():
    if request.method == 'POST':
        if not q("UPDATE enrollments SET status='pending' WHERE student_id=:s AND course_id=:c AND status='rejected'", s=me(), c=request.form['id']):
            q("INSERT INTO enrollments(student_id,course_id) VALUES(:s,:c)", s=me(), c=request.form['id'])
        flash('Enrolment requested'); return
    s = f"%{request.args.get('search','')}%"
    free = q("SELECT id,code,name FROM courses WHERE (code LIKE :s OR name LIKE :s) AND id NOT IN (SELECT course_id FROM enrollments WHERE student_id=:u AND status<>'rejected')", s=s, u=me())
    mine = q("SELECT c.code,c.name,e.status FROM enrollments e JOIN courses c ON c.id=e.course_id WHERE e.student_id=:u", u=me())
    return page('Courses', tables=[Table('Available courses', free, ('Enrol','enrol')), Table('My courses', mine)])

@route('/student/transcript','student')
def transcript():
    return page('My Transcript', tables=[Table('Published results', q("SELECT code,course,semester,grade,points FROM vw_transcript WHERE student_id=:s ORDER BY semester", s=me()))])

def gemini_grade_answer(question, answer, model_answer, keywords):
    """Return a 0-100 score from Gemini; raise on API/configuration errors."""
    api_key = os.getenv('GEMINI_API_KEY', '').strip()
    if not api_key:
        raise RuntimeError('GEMINI_API_KEY is not configured')

    client = genai.Client(api_key=api_key)
    model_name = os.getenv('GEMINI_MODEL', 'gemini-2.5-flash').strip()
    prompt = f"""You are a fair university answer evaluator.
Evaluate the student's answer only against the question and the teacher's model answer.
Award partial credit for correct relevant concepts. Do not require identical wording.
Do not reward unrelated content. Consider the keywords as guidance, not a mandatory exact-word checklist.
Return ONLY one whole number from 0 to 100. Do not include a percent sign or explanation.

Question: {question}
Teacher's model answer: {model_answer}
Important keywords: {keywords or 'Not specified'}
Student's answer: {answer}
"""
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config={'temperature': 0, 'max_output_tokens': 10},
    )
    raw = (response.text or '').strip()
    match = re.fullmatch(r'(?:score\s*[:=]\s*)?(100|[1-9]?\d)', raw, re.IGNORECASE)
    if not match:
        raise ValueError(f'Gemini returned an invalid score: {raw[:80]}')
    return max(0, min(100, int(match.group(1))))


def evaluate_answer(question, answer, model_answer, keywords):
    """Prefer Gemini; safely fall back to the existing local NLP evaluator."""
    if os.getenv('GEMINI_API_KEY', '').strip():
        try:
            return gemini_grade_answer(question, answer, model_answer, keywords), 'Gemini AI'
        except Exception:
            app.logger.exception('Gemini evaluation failed; using local evaluator')
    return grade_answer(answer, model_answer, keywords), 'Local NLP fallback'


def grade_answer(answer, model, keywords):
    stem = PorterStemmer().stem
    words = lambda t: [stem(w) for w in re.findall(r"\w+", t.lower()) if w not in ENGLISH_STOP_WORDS]
    a, m = ' '.join(words(answer)), ' '.join(words(model))
    if not a or not m: return 0
    X = TfidfVectorizer(token_pattern=r"\w+").fit_transform([a, m])
    sim = cosine_similarity(X[0], X[1])[0][0]
    keys = [set(words(k)) for k in (keywords or '').split(',') if words(k)]
    hit = sum(k <= set(a.split()) for k in keys) / len(keys) if keys else sim
    return max(0, min(100, round(100 * (0.7*sim + 0.3*hit))))

OPEN_Q = """SELECT q.id, c.code, q.question FROM questions q JOIN courses c ON c.id=q.course_id
 JOIN enrollments e ON e.course_id=c.id AND e.student_id=:s AND e.status='approved'
 WHERE q.id NOT IN (SELECT question_id FROM submissions WHERE student_id=:s)"""

@route('/student/assessment','student')
def assessment():
    rows = q(OPEN_Q, s=me())
    if request.method == 'POST':
        qid = int(request.form['question'])
        if qid not in [r['id'] for r in rows] or not request.form['answer'].strip(): raise ValueError
        x = q("SELECT * FROM questions WHERE id=:i", i=qid)[0]
        a = request.form['answer'].strip()
        score, evaluator = evaluate_answer(x['question'], a, x['model_answer'], x['keywords'])
        q("INSERT INTO submissions(student_id,question_id,answer,score) VALUES(:s,:q,:a,:c)", s=me(), q=qid, a=a, c=score)
        flash(f'Answer submitted successfully. Initial evaluation completed using {evaluator}; final score will appear after admin approval.')
        return
    opts = [(r['id'], f"{r['code']}: {r['question']}") for r in rows]
    return page('Assessment', [Form('Answer a question','Submit',[F('question','Question','select',options=opts), F('answer','Your answer','textarea')])])

@route('/student/submissions','student')
def my_submissions():
    return page('My Submissions', tables=[Table('Scores appear after approval', q("SELECT q.question, s.answer, s.status, CASE WHEN s.status='approved' THEN s.score END AS score FROM submissions s JOIN questions q ON q.id=s.question_id WHERE s.student_id=:s", s=me()))])

@route('/student/feedback','student')
def feedback():
    if request.method == 'POST':
        if not request.form['message'].strip(): raise ValueError
        q("INSERT INTO feedback(student_id,message) VALUES(:s,:m)", s=me(), m=request.form['message'])
        flash('Sent'); return
    return page('Feedback & Queries', [Form('New query','Send',[F('message','Message','textarea')])], [Table('My queries', q("SELECT message,reply FROM feedback WHERE student_id=:s", s=me()))])

# ---------- Admin modules ----------
@route('/admin','admin')
def admin_home():
    return page('Admin Dashboard', stats=[('Students', count('users',"role='student'")), ('Courses', count('courses')), ('Pending enrolments', count('enrollments',"status='pending'")), ('Pending reviews', count('submissions',"status='pending'"))])

@route('/admin/users','admin')
def users():
    f = request.form
    if request.method == 'POST':
        op = f.get('op', '')
        if op == 'add':
            new_user(f['name'], f['email'], f['password'], f['role'])
            flash('User account created successfully.')
        elif op == 'edit':
            if not f['name'].strip(): raise ValueError
            q("UPDATE users SET name=:n WHERE id=:i", n=f['name'].strip(), i=f['user'])
            flash('User name updated successfully.')
        elif op in ('toggle', 'delete'):
            target_id = int(f['id'])
            target = q("SELECT id, role, active FROM users WHERE id=:i", i=target_id)
            if not target:
                flash('User not found.')
            elif target_id == me():
                flash('You cannot deactivate or delete your own account while logged in.')
            elif target[0]['role'] == 'admin' and target[0]['active'] == 1 and count('users', "role='admin' AND active=1") <= 1 and op == 'toggle':
                flash('The last active admin account cannot be deactivated.')
            elif op == 'toggle':
                q("UPDATE users SET active = CASE WHEN active=1 THEN 0 ELSE 1 END WHERE id=:i", i=target_id)
                log(f"User {target_id} {'deactivated' if target[0]['active'] else 'activated'}")
                flash('User deactivated successfully.' if target[0]['active'] else 'User activated successfully.')
            else:
                # Keep academic history intact: users with linked records should be deactivated instead.
                linked = sum(count(table, f"{column}=:i", i=target_id) for table, column in (
                    ('enrollments','student_id'), ('results','student_id'),
                    ('submissions','student_id'), ('feedback','student_id')
                )) if target[0]['role'] == 'student' else 0
                if linked:
                    flash('This student has linked academic records and cannot be permanently deleted. Deactivate the account instead.')
                elif target[0]['role'] == 'admin' and target[0]['active'] == 1 and count('users', "role='admin' AND active=1") <= 1:
                    flash('The last active admin account cannot be deleted.')
                else:
                    q("DELETE FROM users WHERE id=:i", i=target_id)
                    log(f"User {target_id} permanently deleted")
                    flash('User deleted successfully.')
        return
    s = f"%{request.args.get('search','')}%"
    everyone = options("SELECT id, email AS label FROM users")
    return page('User Management', [Form('Add user','Add',USER_FIELDS()+[F('role','Role','select',options=[('student','Student'),('admin','Admin')])], op='add'),
        Form('Rename user','Save',[F('user','User','select',options=everyone), F('name','New name')], op='edit')],
        [Table('Users', q("SELECT id,name,email,role,active FROM users WHERE name LIKE :s OR email LIKE :s", s=s), ('toggle','toggle'), ('Delete','delete'))])

@route('/admin/courses','admin')
def manage_courses():
    f = request.form
    if request.method == 'POST':
        op = f['op']
        if op in ('add','edit') and not (f['code'].strip() and f['name'].strip()): raise ValueError
        if op == 'add': q("INSERT INTO courses(code,name) VALUES(:c,:n)", c=f['code'], n=f['name'])
        elif op == 'edit': q("UPDATE courses SET code=:c,name=:n WHERE id=:i", c=f['code'], n=f['name'], i=f['course'])
        elif op == 'delete': q("DELETE FROM courses WHERE id=:i", i=f['id'])
        else: q("UPDATE enrollments SET status=:s WHERE id=:i", s='approved' if op=='approve' else 'rejected', i=f['id'])
        log(f"Course/enrolment action: {op}"); return
    base = [F('code','Code'), F('name','Name')]
    return page('Courses & Enrolments', [Form('Add course','Add',base,op='add'), Form('Edit course','Save',[F('course','Course','select',options=options("SELECT id, code AS label FROM courses"))]+base,op='edit')],
        [Table('Courses', q("SELECT id,code,name FROM courses"), ('Delete','delete')),
         Table('Pending enrolments', q("SELECT e.id,u.name,u.email,c.code FROM enrollments e JOIN users u ON u.id=e.student_id JOIN courses c ON c.id=e.course_id WHERE e.status='pending'"), ('Approve','approve'), ('Reject','reject'))])

@route('/admin/questions','admin')
def questions():
    f = request.form
    if request.method == 'POST':
        if f['op'] == 'add':
            if not (f['question'].strip() and f['model'].strip()): raise ValueError
            q("INSERT INTO questions(course_id,question,model_answer,keywords) VALUES(:c,:q,:m,:k)", c=f['course'], q=f['question'], m=f['model'], k=f['keywords'])
        elif f['op'] == 'pick':
            x = q("SELECT * FROM questions WHERE id=:i", i=f['id'])[0]
            return page('Edit Question', [Form('Edit question','Save changes',[F('question','Question','textarea',x['question']), F('model','Model answer','textarea',x['model_answer']), F('keywords','Keywords (comma separated)',value=x['keywords'] or '')], op='edit', id=x['id'])])
        elif f['op'] == 'edit':
            if not (f['question'].strip() and f['model'].strip()): raise ValueError
            q("UPDATE questions SET question=:q,model_answer=:m,keywords=:k WHERE id=:i", q=f['question'], m=f['model'], k=f['keywords'], i=f['id'])
            flash('Question updated')
        else: q("DELETE FROM questions WHERE id=:i", i=f['id'])
        return
    return page('Question Bank', [Form('Add question','Add',[F('course','Course','select',options=options("SELECT id, code AS label FROM courses")), F('question','Question','textarea'), F('model','Model answer','textarea'), F('keywords','Keywords (comma separated)')], op='add')],
        [Table('Questions', q("SELECT q.id,c.code,q.question,q.keywords FROM questions q JOIN courses c ON c.id=q.course_id"), ('Edit','pick'), ('Delete','delete'))])

@route('/admin/results','admin')
def results():
    f = request.form
    pairs = options("SELECT e.id, CONCAT(u.email,' - ',c.code) AS label FROM enrollments e JOIN users u ON u.id=e.student_id JOIN courses c ON c.id=e.course_id WHERE e.status='approved'")
    if request.method == 'POST':
        op = f['op']
        if op == 'add':
            e = q("SELECT * FROM enrollments WHERE id=:i AND status='approved'", i=f['enrolment'])[0]
            if not re.match(r"(Spring|Summer|Fall) \d{4}$", f['semester']): raise ValueError
            q("INSERT INTO results(student_id,course_id,grade,semester) VALUES(:s,:c,:g,:m)", s=e['student_id'], c=e['course_id'], g=f['grade'], m=f['semester'])
        elif op == 'edit':
            q("UPDATE results SET grade=:g, status='draft' WHERE id=:i", g=f['grade'], i=f['result'])
            flash('Grade updated. Publish again so the student can see it.')
        elif op == 'delete': q("DELETE FROM results WHERE id=:i", i=f['id'])
        elif engine.dialect.name == 'mssql': q("EXEC sp_publish_result :i", i=f['id'])
        else: q("UPDATE results SET status='published' WHERE id=:i", i=f['id'])
        return
    rows = q("SELECT r.id,u.email,c.code,r.semester,r.grade,r.status FROM results r JOIN users u ON u.id=r.student_id JOIN courses c ON c.id=r.course_id")
    grade = F('grade','Grade','select',options=[(g,g) for g in GRADES])
    return page('Result Management', [Form('Add result','Save draft',[F('enrolment','Student and course','select',options=pairs), grade, F('semester','Semester (e.g. Fall 2026)')], op='add'),
        Form('Change grade','Update',[F('result','Result','select',options=[(r['id'], f"#{r['id']} {r['email']} {r['code']}") for r in rows]), grade], op='edit')],
        [Table('Results', rows, ('Publish','publish'), ('Delete','delete'))])

@route('/admin/reviews','admin')
def reviews():
    f = request.form
    if request.method == 'POST':
        if f['op'] == 'override': q("UPDATE submissions SET score=:s,status='approved' WHERE id=:i", s=int(f['score']), i=f['submission'])
        else: q("UPDATE submissions SET status='approved' WHERE id=:i", i=f['id'])
        log('Submission score approved'); return
    rows = q("SELECT s.id,u.email,q.question,s.answer,s.score,s.status FROM submissions s JOIN users u ON u.id=s.student_id JOIN questions q ON q.id=s.question_id")
    return page('Submission Review', [Form('Override score','Save',[F('submission','Submission','select',options=[(r['id'], f"#{r['id']} {r['email']}") for r in rows]), F('score','Score (0-100)','number')], op='override')],
        [Table('Submissions', rows, ('Approve','approve'))])

@route('/admin/reports','admin')
def reports():
    return page('Reports & Analytics', tables=[Table('Course performance', q("SELECT * FROM vw_course_report")),
        Table('Grade distribution', q("SELECT grade, COUNT(*) AS students FROM results GROUP BY grade"))])

@route('/admin/logs','admin')
def logs():
    return page('System Logs', tables=[Table('Audit trail', q("SELECT created_at, action FROM audit_logs ORDER BY id DESC"))])

@route('/admin/queries','admin')
def queries():
    if request.method == 'POST':
        q("UPDATE feedback SET reply=:r WHERE id=:i", r=request.form['reply'], i=request.form['query']); return
    rows = q("SELECT f.id,u.email,f.message,f.reply FROM feedback f JOIN users u ON u.id=f.student_id")
    return page('Query Inbox', [Form('Reply','Send reply',[F('query','Query','select',options=[(r['id'], f"#{r['id']} {r['email']}") for r in rows]), F('reply','Reply','textarea')])], [Table('Queries', rows)])

if __name__ == '__main__':
    if sys.argv[1:] == ['init']:
        for stmt in re.split(r"^GO\s*$", open('schema.sql').read(), flags=re.M):
            with engine.begin() as c: c.exec_driver_sql(stmt)
        print('Database ready')
    elif sys.argv[1:] == ['admin']:
        new_user(input('Name: '), input('Email: '), input('Password (8+): '), 'admin'); print('Admin created')
    else:
        app.run(debug=False)
