from flask import Flask, render_template, request, redirect, url_for, flash, session, g
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
import random
import secrets
import hmac
import string
import gzip as _gzip
import os
from datetime import datetime
from functools import wraps

app = Flask(__name__)

app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'secret-santa-2026-super-secret-key')
app.config['MAX_CONTENT_LENGTH'] = 64 * 1024
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = bool(os.environ.get('RENDER'))

database_url = os.environ.get('DATABASE_URL')
if database_url:
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql://", 1)
    app.config['SQLALCHEMY_DATABASE_URI'] = database_url
else:
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///secret_santa.db'

app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'pool_pre_ping': True,
    'pool_recycle': 300,
}
if database_url:
    app.config['SQLALCHEMY_ENGINE_OPTIONS'].update({
        'pool_size': 5,
        'max_overflow': 5,
        'pool_timeout': 30,
    })

db = SQLAlchemy(app, session_options={'expire_on_commit': False})

HASH_PREFIXES = ('pbkdf2:', 'scrypt:', 'argon2:')
HASH_METHOD = 'pbkdf2:sha256'
RNG = random.SystemRandom()


# ==================== МОДЕЛИ ====================

class Room(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False, index=True)
    title = db.Column(db.String(200), default='Тайный Санта 2026')
    budget = db.Column(db.Integer, default=500)
    deadline = db.Column(db.String(50), default='16 декабря 2026')
    admin_password = db.Column(db.String(255), nullable=False)
    is_drawn = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    participants = db.relationship('Participant', backref='room', lazy='dynamic',
                                   cascade='all, delete-orphan')


class Participant(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    room_id = db.Column(db.Integer, db.ForeignKey('room.id'), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    wishes = db.Column(db.Text, default='')
    secret_code = db.Column(db.String(20), unique=True, nullable=True)
    assigned_to = db.Column(db.Integer, db.ForeignKey('participant.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    viewed_at = db.Column(db.DateTime, nullable=True)
    viewed_count = db.Column(db.Integer, nullable=False, default=0, server_default='0')

    assigned_participant = db.relationship('Participant', remote_side=[id], backref='givers')

    __table_args__ = (
        db.Index('ix_participant_room_created', 'room_id', 'created_at'),
    )


# ==================== КОНФИГ ====================

MY_ROOM_CODE = 'maxim'
MY_ROOM_PASSWORD = os.environ.get('ADMIN_PASSWORD', 'Mukaltin')
SUPER_ADMIN_PASSWORD = os.environ.get('SUPER_ADMIN_PASSWORD', MY_ROOM_PASSWORD)


# ==================== ПАРОЛИ ====================

def is_hashed(value):
    return value.startswith(HASH_PREFIXES)


def hash_password(plain):
    return generate_password_hash(plain, method=HASH_METHOD)


def verify_password(stored, plain):
    if is_hashed(stored):
        return check_password_hash(stored, plain)
    return hmac.compare_digest(stored.encode('utf-8'), plain.encode('utf-8'))


# ==================== КЭШ КОМНАТЫ ====================

def _room_cache():
    if not hasattr(g, '_rooms'):
        g._rooms = {}
    return g._rooms


def get_room(code):
    cache = _room_cache()
    if code not in cache:
        cache[code] = Room.query.filter_by(code=code).first()
    return cache[code]


def _remember(room):
    _room_cache()[room.code] = room


def ensure_my_room():
    room = get_room(MY_ROOM_CODE)
    if not room:
        room = Room(
            code=MY_ROOM_CODE,
            title='Тайный Санта 2026',
            budget=500,
            deadline='16 декабря 2026',
            admin_password=hash_password(MY_ROOM_PASSWORD)
        )
        db.session.add(room)
        db.session.commit()
        _remember(room)
    return room


def generate_room_code():
    chars = string.ascii_lowercase + string.digits
    while True:
        code = ''.join(secrets.choice(chars) for _ in range(6))
        if not get_room(code):
            return code


def generate_secret_code():
    chars = string.ascii_uppercase + string.digits
    chars = chars.replace('O', '').replace('0', '').replace('I', '').replace('1', '').replace('L', '')
    while True:
        code = ''.join(secrets.choice(chars) for _ in range(8))
        if not Participant.query.filter_by(secret_code=code).first():
            return code


def normalize_code(raw):
    return ''.join(c for c in (raw or '').upper() if c.isalnum())


def admin_session_key(room_id):
    return f'admin_room_{room_id}'


def admin_required(f):
    @wraps(f)
    def decorated(room_code, *args, **kwargs):
        room = get_room(room_code)
        if not room:
            flash('Комната не найдена!', 'error')
            return redirect(url_for('index'))
        if session.get(admin_session_key(room.id)) or session.get('super_admin'):
            return f(room_code, *args, **kwargs)
        return redirect(url_for('admin_login', room_code=room_code, next=request.url))
    return decorated


def draw_names(room):
    participants = room.participants.order_by(Participant.id).all()
    if len(participants) < 3:
        return False, "Нужно минимум 3 участника!"
    for attempt in range(1000):
        indices = list(range(len(participants)))
        RNG.shuffle(indices)
        if all(i != idx for i, idx in enumerate(indices)):
            for i, participant in enumerate(participants):
                participant.secret_code = generate_secret_code()
                participant.assigned_to = participants[indices[i]].id
                participant.viewed_at = None
                participant.viewed_count = 0
            db.session.commit()
            return True, f"Жеребьевка проведена для {len(participants)} участников!"
    return False, "Не удалось провести жеребьевку."


@app.after_request
def security_headers(resp):
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('X-Frame-Options', 'DENY')
    resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    return resp


@app.after_request
def compress_response(resp):
    if resp.status_code != 200 or resp.direct_passthrough:
        return resp
    if 'Content-Encoding' in resp.headers:
        return resp
    if 'no-transform' in resp.headers.get('Cache-Control', ''):
        return resp
    if resp.mimetype not in ('text/html', 'text/plain', 'application/json', 'text/css', 'application/javascript'):
        return resp
    if 'gzip' not in request.headers.get('Accept-Encoding', '').lower():
        return resp
    data = resp.get_data()
    if len(data) < 1024:
        return resp
    packed = _gzip.compress(data, 6, mtime=0)
    if len(packed) >= len(data):
        return resp
    resp.set_data(packed)
    resp.headers['Content-Encoding'] = 'gzip'
    resp.headers['Content-Length'] = len(packed)
    resp.headers.add('Vary', 'Accept-Encoding')
    return resp


@app.context_processor
def inject_room():
    room = None
    if request.endpoint and request.endpoint.startswith('room_'):
        room_code = request.view_args.get('room_code') if request.view_args else None
        if room_code:
            room = get_room(room_code)
    elif request.endpoint == 'index':
        room = ensure_my_room()
    return dict(room=room)


# ==================== МАРШРУТЫ ====================

@app.route('/healthz')
def healthz():
    return 'ok', 200, {'Content-Type': 'text/plain; charset=utf-8'}


@app.route('/')
def index():
    room = ensure_my_room()
    return redirect(url_for('room_home', room_code=room.code))


@app.route('/new')
def new_room():
    return render_template('create_room.html')


@app.route('/create', methods=['POST'])
def create_room():
    title = request.form.get('title', 'Тайный Санта').strip()[:200]
    budget_raw = request.form.get('budget', '500').strip()
    deadline = request.form.get('deadline', '16 декабря 2026').strip()[:50]
    password = request.form.get('password', '').strip()[:128]

    if not title:
        title = 'Тайный Санта'
    if not password:
        flash('Пароль администратора обязателен!', 'error')
        return redirect(url_for('new_room'))

    try:
        budget = max(0, min(1000000, int(budget_raw)))
    except ValueError:
        budget = 500

    code = generate_room_code()
    room = Room(
        code=code,
        title=title,
        budget=budget,
        deadline=deadline or '16 декабря 2026',
        admin_password=hash_password(password)
    )
    db.session.add(room)
    db.session.commit()
    _remember(room)

    session[admin_session_key(room.id)] = True

    flash(f'Комната создана! Ваша ссылка: /room/{code}', 'success')
    return redirect(url_for('room_home', room_code=code))


@app.route('/room/<room_code>')
def room_home(room_code):
    room = get_room(room_code)
    if not room:
        flash('Комната не найдена!', 'error')
        return redirect(url_for('index'))

    is_admin = session.get(admin_session_key(room.id)) or session.get('super_admin')
    participants = room.participants.order_by(Participant.created_at.desc()).all()

    return render_template('room.html', room=room,
                           participants_count=len(participants),
                           participants=participants,
                           is_admin=is_admin)


@app.route('/room/<room_code>/admin-login', methods=['GET', 'POST'])
def admin_login(room_code):
    room = get_room(room_code)
    if not room:
        flash('Комната не найдена!', 'error')
        return redirect(url_for('index'))

    if request.method == 'POST':
        password = request.form.get('password', '')
        if verify_password(room.admin_password, password):
            if not is_hashed(room.admin_password):
                room.admin_password = hash_password(password)
                db.session.commit()
            session[admin_session_key(room.id)] = True
            flash('Вы вошли как администратор!', 'success')
            return redirect(url_for('room_home', room_code=room_code))
        flash('Неверный пароль!', 'error')

    return render_template('admin_login.html', room=room)


@app.route('/room/<room_code>/admin-logout')
def admin_logout(room_code):
    room = get_room(room_code)
    if room:
        session.pop(admin_session_key(room.id), None)
    flash('Вы вышли из админки.', 'info')
    return redirect(url_for('room_home', room_code=room_code))


@app.route('/room/<room_code>/add', methods=['POST'])
def add_participant(room_code):
    room = get_room(room_code)
    if not room:
        flash('Комната не найдена!', 'error')
        return redirect(url_for('index'))

    name = request.form.get('name', '').strip()[:100]
    wishes = request.form.get('wishes', '').strip()[:2000]

    if not name:
        flash('Введите имя!', 'error')
        return redirect(url_for('room_home', room_code=room_code))

    existing = Participant.query.filter_by(room_id=room.id, name=name).first()
    if existing:
        flash(f'Имя "{name}" уже занято в этой комнате!', 'error')
        return redirect(url_for('room_home', room_code=room_code))

    participant = Participant(room_id=room.id, name=name, wishes=wishes)
    db.session.add(participant)
    db.session.commit()
    flash(f'{name} добавлен в игру!', 'success')
    return redirect(url_for('room_home', room_code=room_code))


@app.route('/room/<room_code>/remove/<int:participant_id>', methods=['POST'])
@admin_required
def remove_participant(room_code, participant_id):
    room = get_room(room_code)
    participant = Participant.query.filter_by(id=participant_id, room_id=room.id).first_or_404()
    name = participant.name
    db.session.delete(participant)
    db.session.commit()
    flash(f'{name} удалён.', 'info')
    return redirect(url_for('room_home', room_code=room_code))


@app.route('/room/<room_code>/draw', methods=['POST'])
@admin_required
def draw(room_code):
    room = get_room(room_code)
    success, message = draw_names(room)
    if success:
        room.is_drawn = True
        db.session.commit()
        flash(f'✅ {message}', 'success')
        return redirect(url_for('codes', room_code=room_code))
    flash(message, 'error')
    return redirect(url_for('room_home', room_code=room_code))


@app.route('/room/<room_code>/redraw', methods=['POST'])
@admin_required
def redraw(room_code):
    room = get_room(room_code)
    if not room.is_drawn:
        flash('Сначала проведите первую жеребьевку!', 'error')
        return redirect(url_for('room_home', room_code=room_code))

    for p in room.participants.all():
        p.secret_code = None
        p.assigned_to = None
        p.viewed_at = None
        p.viewed_count = 0
    db.session.commit()

    success, message = draw_names(room)
    if success:
        flash(f'🔄 Пережеребьевка проведена! {message}', 'success')
        return redirect(url_for('codes', room_code=room_code))
    flash(message, 'error')
    return redirect(url_for('room_home', room_code=room_code))


@app.route('/room/<room_code>/codes')
@admin_required
def codes(room_code):
    room = get_room(room_code)
    participants = room.participants.order_by(Participant.created_at).all()
    return render_template('codes.html', room=room, participants=participants)


@app.route('/room/<room_code>/check', methods=['GET', 'POST'])
def check(room_code):
    room = get_room(room_code)
    if not room:
        flash('Комната не найдена!', 'error')
        return redirect(url_for('index'))

    result = None
    show_wishes = False
    pending = None
    warn_viewed = False

    if request.method == 'POST':
        code = normalize_code(request.form.get('code', ''))
        show_wishes = request.form.get('show_wishes') == 'yes'
        confirmed = request.form.get('confirm') == 'yes'

        if not code:
            flash('Введите секретный код!', 'error')
        else:
            participant = (Participant.query
                           .options(db.joinedload(Participant.assigned_participant))
                           .filter_by(secret_code=code).first())
            if not participant or participant.room_id != room.id:
                if len(code) < 8:
                    flash(f'Код выглядит неполным: {len(code)} символов вместо 8. Скопируйте его целиком, без пробелов.', 'error')
                elif len(code) > 8:
                    flash('Код слишком длинный: должно быть ровно 8 символов. Уберите лишнее.', 'error')
                else:
                    flash('Неверный код. Сверьте символы: в кодах не бывает O, 0, I, 1 и L.', 'error')
            elif show_wishes:
                result = {'giver': participant, 'receiver': participant.assigned_participant}
                show_wishes = True
            elif confirmed:
                skey = f'viewed_{participant.secret_code}'
                warn_viewed = (participant.viewed_count or 0) > 0 and not session.get(skey)
                participant.viewed_count = (participant.viewed_count or 0) + 1
                participant.viewed_at = datetime.utcnow()
                db.session.commit()
                session[skey] = True
                result = {'giver': participant, 'receiver': participant.assigned_participant}
            else:
                pending = participant

    return render_template('check.html', room=room, result=result,
                           show_wishes=show_wishes, pending=pending, warn_viewed=warn_viewed)


@app.route('/room/<room_code>/participants')
def participants(room_code):
    room = get_room(room_code)
    if not room:
        flash('Комната не найдена!', 'error')
        return redirect(url_for('index'))

    is_admin = session.get(admin_session_key(room.id)) or session.get('super_admin')
    all_participants = room.participants.order_by(Participant.created_at).all()
    return render_template('participants.html', room=room, participants=all_participants, is_admin=is_admin)


@app.route('/room/<room_code>/reset', methods=['POST'])
@admin_required
def reset(room_code):
    room = get_room(room_code)
    Participant.query.filter_by(room_id=room.id).delete(synchronize_session=False)
    room.is_drawn = False
    db.session.commit()
    flash('Комната сброшена.', 'info')
    return redirect(url_for('room_home', room_code=room_code))


@app.route('/room/<room_code>/delete', methods=['POST'])
@admin_required
def delete_room(room_code):
    room = get_room(room_code)
    if not room:
        flash('Комната не найдена!', 'error')
        return redirect(url_for('index'))

    room_title = room.title
    Participant.query.filter_by(room_id=room.id).delete(synchronize_session=False)
    db.session.delete(room)
    db.session.commit()
    _room_cache().pop(room_code, None)

    flash(f'Комната "{room_title}" полностью удалена!', 'success')
    return redirect(url_for('super_admin') if session.get('super_admin') else url_for('new_room'))


# ==================== ГЛАВНАЯ АДМИН-ПАНЕЛЬ ====================

@app.route('/admin')
def super_admin():
    if not session.get('super_admin'):
        return redirect(url_for('super_admin_login'))

    rows = (db.session.query(Room, db.func.count(Participant.id))
            .outerjoin(Participant, Participant.room_id == Room.id)
            .group_by(Room.id)
            .order_by(Room.created_at.desc())
            .all())

    rooms_stats = [{'room': r, 'participants_count': c, 'is_drawn': r.is_drawn} for r, c in rows]
    return render_template('admin_panel.html', rooms_stats=rooms_stats)


@app.route('/admin/login', methods=['GET', 'POST'])
def super_admin_login():
    if request.method == 'POST':
        password = request.form.get('password', '')
        if hmac.compare_digest(password.encode('utf-8'), SUPER_ADMIN_PASSWORD.encode('utf-8')):
            session['super_admin'] = True
            flash('Вы вошли в главную админ-панель!', 'success')
            return redirect(url_for('super_admin'))
        flash('Неверный пароль!', 'error')

    return render_template('super_admin_login.html')


@app.route('/admin/logout')
def super_admin_logout():
    session.pop('super_admin', None)
    flash('Вы вышли из админ-панели.', 'info')
    return redirect(url_for('index'))


@app.route('/admin/enter/<room_code>')
def admin_enter_room(room_code):
    if not session.get('super_admin'):
        flash('Сначала войдите в админ-панель!', 'error')
        return redirect(url_for('super_admin_login'))

    room = get_room(room_code)
    if not room:
        flash('Комната не найдена!', 'error')
        return redirect(url_for('super_admin'))

    session[admin_session_key(room.id)] = True
    flash(f'Вы вошли в комнату "{room.title}" как администратор!', 'success')
    return redirect(url_for('room_home', room_code=room.code))


# ==================== МИГРАЦИИ СТАРОЙ БД ====================

def _add_column_if_missing(with_if, without_if):
    for ddl in (with_if, without_if):
        try:
            db.session.execute(db.text(ddl))
            db.session.commit()
            return
        except Exception:
            db.session.rollback()


def _widen_password_column():
    if db.engine.dialect.name != 'postgresql':
        return
    try:
        db.session.execute(db.text(
            'ALTER TABLE room ALTER COLUMN admin_password TYPE VARCHAR(255)'))
        db.session.commit()
    except Exception:
        db.session.rollback()


with app.app_context():
    db.create_all()
    _widen_password_column()
    try:
        db.session.execute(db.text(
            'CREATE INDEX IF NOT EXISTS ix_participant_room_created ON participant (room_id, created_at)'))
        db.session.execute(db.text(
            'CREATE INDEX IF NOT EXISTS ix_room_created ON room (created_at)'))
        db.session.commit()
    except Exception:
        db.session.rollback()
    _add_column_if_missing(
        'ALTER TABLE participant ADD COLUMN IF NOT EXISTS viewed_at TIMESTAMP',
        'ALTER TABLE participant ADD COLUMN viewed_at TIMESTAMP')
    _add_column_if_missing(
        "ALTER TABLE participant ADD COLUMN IF NOT EXISTS viewed_count INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE participant ADD COLUMN viewed_count INTEGER NOT NULL DEFAULT 0")
    ensure_my_room()

if __name__ == '__main__':
    print("=" * 50)
    print("🎅 Тайный Санта 2026 - Multi-Room")
    print(f"Ваша комната: http://127.0.0.1:5000/room/{MY_ROOM_CODE}")
    print(f"Админ-панель:   http://127.0.0.1:5000/admin")
    print("=" * 50)
    app.run(debug=True, port=5000, host='0.0.0.0')