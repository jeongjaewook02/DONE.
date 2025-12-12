import sqlite3
import os
import hashlib
from datetime import timedelta
from flask import Flask, render_template, request, redirect, url_for, session, g, jsonify, Response, stream_with_context
import google.generativeai as genai

app = Flask(__name__)
app.secret_key = 'super_secret_key_military_ops'

# [설정] 세션 유효 시간 30분 (30분간 활동 없으면 자동 로그아웃)
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(minutes=30)

# ====================================================
# ⭐ [필수] API KEY 설정 ⭐
# ====================================================
# 터미널에서 export GOOGLE_API_KEY="키값" 명령어로 설정하거나,
# 테스트를 위해 아래 주석을 풀고 키를 직접 넣으셔도 됩니다.
# os.environ["GOOGLE_API_KEY"] = "AIzaSyCtk0CjWcyFsohQGLdLo4IP8GMAkFb64tU"

# 전역 변수
model = None
DB_FILE = 'database.db'
DOCUMENT_PATH = 'military_manual.txt'

# ====================================================
# 1. AI 초기화 (사용 가능한 모델 자동 스캔)
# ====================================================
def init_ai_system():
    global model
    api_key = os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        print("❌ [오류] API Key가 설정되지 않았습니다.")
        return False

    try:
        genai.configure(api_key=api_key)

        print("🔍 사용 가능한 AI 모델을 검색 중...")
        available_model = None

        # 구글 서버에 현재 키로 쓸 수 있는 모델 목록을 요청
        for m in genai.list_models():
            if 'generateContent' in m.supported_generation_methods:
                # 텍스트 생성이 가능한 모델만 찾음
                if 'gemini' in m.name:
                    available_model = m.name
                    break # 첫 번째 발견된 Gemini 모델 사용

        if available_model:
            model = genai.GenerativeModel(available_model)
            print(f"✅ [시스템] AI 연결 성공! (모델명: {available_model})")
            return True
        else:
            print("❌ [치명적 오류] 사용 가능한 Gemini 모델을 찾지 못했습니다.")
            return False

    except Exception as e:
        print(f"❌ [오류] AI 초기화 실패: {e}")
        return False

# ====================================================
# 2. 데이터베이스 및 보안 등급
# ====================================================
RANK_HIERARCHY = {"관리자": 0, "1급": 1, "2급": 2, "3급": 3}

def can_access(user_rank, target_rank):
    u = RANK_HIERARCHY.get(user_rank, 99)
    t = RANK_HIERARCHY.get(target_rank, 99)
    return u <= t

def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect(DB_FILE)
        db.row_factory = sqlite3.Row
    return db

@app.teardown_appcontext
def close_connection(e):
    db = getattr(g, '_database', None)
    if db is not None: db.close()

def init_db():
    with app.app_context():
        db = get_db()
        db.execute('CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT UNIQUE, password TEXT, rank TEXT)')
        db.execute('''CREATE TABLE IF NOT EXISTS military_unit (
            id INTEGER PRIMARY KEY, name VARCHAR(100), type VARCHAR(50),
            latitude FLOAT, longitude FLOAT, size VARCHAR(100),
            weapons VARCHAR(200), visibility_rank VARCHAR(20))''')
        db.commit()

init_db()

def hash_password(pw): return hashlib.sha256(pw.encode()).hexdigest()

def get_user(username, password=None):
    db = get_db()
    if password: return db.execute("SELECT * FROM users WHERE username=? AND password=?", (username, hash_password(password))).fetchone()
    return db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()

def add_user(username, password, rank_code):
    ranks = {"0000": "관리자", "1111": "1급", "2222": "2급", "3333": "3급"}
    rank = ranks.get(rank_code)
    if not rank: return False, "잘못된 인증번호"
    try:
        get_db().execute("INSERT INTO users (username, password, rank) VALUES (?, ?, ?)", (username, hash_password(password), rank))
        get_db().commit()
        return True, "가입 성공"
    except: return False, "ID 중복"

# ====================================================
# 3. 라우트 (Routes)
# ====================================================
@app.before_request
def check_ai():
    if model is None: init_ai_system()

@app.route('/')
def home(): return redirect(url_for('login'))

@app.route('/login', methods=['GET','POST'])
def login():
    if request.method == 'POST':
        u = get_user(request.form['username'], request.form['password'])
        if u:
            # 로그인 성공 시 세션 설정
            session.permanent = True  # ⭐ [핵심] 30분 카운트다운 시작
            session['logged_in'] = True
            session['username'] = u['username']
            session['rank'] = u['rank']
            return redirect(url_for('index'))
        return render_template('login.html', error='로그인 실패')
    return render_template('login.html', message=request.args.get('message'))

@app.route('/register', methods=['GET','POST'])
def register():
    if request.method == 'POST':
        ok, msg = add_user(request.form['username'], request.form['password'], request.form['rank_code'])
        return redirect(url_for('login', message=msg)) if ok else render_template('register.html', error=msg)
    return render_template('register.html')

@app.route('/api/add_unit', methods=['POST'])
def add_unit():
    if not session.get('logged_in'): return jsonify({"error":"로그인 필요"}), 401
    d = request.json
    if not can_access(session['rank'], d['visibility_rank']): return jsonify({"error":"권한 부족"}), 403
    try:
        get_db().execute('INSERT INTO military_unit (name, type, latitude, longitude, size, weapons, visibility_rank) VALUES (?,?,?,?,?,?,?)',
                         (d['name'], d['type'], float(d['latitude']), float(d['longitude']), d['size'], d['weapons'], d['visibility_rank']))
        get_db().commit()
        return jsonify({"message":"배치 완료"})
    except Exception as e: return jsonify({"error":str(e)}), 500

@app.route('/api/delete_unit/<int:uid>', methods=['DELETE'])
def del_unit(uid):
    if not session.get('logged_in'): return jsonify({"error":"로그인 필요"}), 401
    db = get_db()
    u = db.execute('SELECT visibility_rank FROM military_unit WHERE id=?', (uid,)).fetchone()
    if u and can_access(session['rank'], u['visibility_rank']):
        db.execute('DELETE FROM military_unit WHERE id=?', (uid,))
        db.commit()
        return jsonify({"message":"삭제 완료"})
    return jsonify({"error":"권한 부족"}), 403

@app.route('/api/units')
def list_units():
    if not session.get('logged_in'): return jsonify({"error":"로그인 필요"}), 401
    units = get_db().execute('SELECT * FROM military_unit').fetchall()
    return jsonify([dict(u) for u in units if can_access(session['rank'], u['visibility_rank'])])

@app.route('/index')
def index():
    if not session.get('logged_in'): return redirect(url_for('login'))
    return render_template('index.html', username=session['username'], rank=session['rank'])

@app.route('/logout')
def logout(): session.clear(); return redirect(url_for('login'))

@app.route('/query', methods=['POST'])
def query():
    if not model: return {"answer": "AI 모델 연결 실패 (서버 로그 확인)"}, 500
    q = request.json.get('query')
    if not q: return {"answer": "질문 입력 필요"}, 400

    manual = "기본 교범"
    if os.path.exists(DOCUMENT_PATH):
        with open(DOCUMENT_PATH, 'r', encoding='utf-8') as f: manual = f.read()

    prompt = f"""
    당신은 아군 사령부의 [수석 작전 참모]입니다.
    아래 [교범]을 바탕으로 질문에 대해 군대식(~다, ~까)으로 명확히 답하십시오.

    [교범]: {manual}
    [질문]: {q}
    [답변]:
    """

    def generate():
        try:
            response = model.generate_content(prompt, stream=True)
            for chunk in response:
                if chunk.text: yield chunk.text
        except Exception as e: yield f"통신 오류: {str(e)}"

    return Response(stream_with_context(generate()), content_type='text/plain; charset=utf-8')

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)
