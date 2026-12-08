from flask import Flask, render_template, request, redirect, url_for, flash, session
from flask_sqlalchemy import SQLAlchemy
import random
import string
import os
from datetime import datetime, timedelta
from functools import wraps

app = Flask(__name__)

app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'secret-santa-2026-super-secret-key')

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

db = SQLAlchemy(app)


# ==================== МОДЕЛИ ====================

class Room(db.Model):
    """Комната (отдельная игра)"""
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False, index=True)
    title = db.Column(db.String(200), default='Тайный Санта 2026')
    budget = db.Column(db.Integer, default=500)
    deadline = db.Column(db.String(50), default='16 декабря 2026')
    admin_password = db.Column(db.String(100), nullable=False)
    is_drawn = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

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

    assigned_participant = db.relationship('Participant', remote_side=[id], backref='givers')


class CodeAttempt(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    room_id = db.Column(db.Integer, db.ForeignKey('room.id'), nullable=False)
    ip_address = db.Column(db.String(50), nullable=False)
    attempted_at = db.Column(db.DateTime, default=datetime.utcnow)
    success = db.Column(db.Boolean, default=False)


# ==================== КОНФИГ ВАШЕЙ КОМНАТЫ ====================

MY_ROOM_CODE = 'maxim'
MY_ROOM_PASSWORD = os.environ.get('ADMIN_PASSWORD', 'Mukaltin')
SUPER_ADMIN_PASSWORD = os.environ.get('SUPER_ADMIN_PASSWORD', MY_ROOM_PASSWORD)


# ==================== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ====================

def get_room(code):
    return Room.query.filter_by(code=code).first()


def ensure_my_room():
    room = get_room(MY_ROOM_CODE)
    if not room:
        room = Room(
            code=MY_ROOM_CODE,
            title='Тайный Санта 2026',
            budget=500,
            deadline='16 декабря 2026',
            admin_password=MY_ROOM_PASSWORD
        )
        db.session.add(room)
        db.session.commit()
    return room


def generate_room_code():
    chars = string.ascii_lowercase + string.digits
    while True:
        code = ''.join(random.choice(chars) for _ in range(6))
        if not get_room(code):
            return code


def generate_secret_code():
    chars = string.ascii_uppercase + string.digits
    chars = chars.replace('O', '').replace('0', '').replace('I', '').replace('1', '').replace('L', '')
    while True:
        code = ''.join(random.choice(chars) for _ in range(8))
        if not Participant.query.filter_by(secret_code=code).first():
            return code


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
    participants = room.participants.all()
    if len(participants) < 3:
        return False, "Нужно минимум 3 участника!"
    for attempt in range(1000):
        indices = list(range(len(participants)))
        random.shuffle(indices)
        valid = True
        for i, idx in enumerate(indices):
            if i == idx:
                valid = False
                break
        if valid:
            for i, participant in enumerate(participants):
                participant.secret_code = generate_secret_code()
                participant.assigned_to = participants[indices[i]].id
            db.session.commit()
            return True, f"Жеребьевка проведена для {len(participants)} участников!"
    return False, "Не удалось провести жеребьевку."


# ==================== CONTEXT PROCESSOR ====================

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

@app.route('/')
def index():
    room = ensure_my_room()
    return redirect(url_for('room_home', room_code=room.code))


@app.route('/new')
def new_room():
    return render_template('create_room.html')


@app.route('/create', methods=['POST'])
def create_room():
    title = request.form.get('title', 'Тайный Санта').strip()
    budget = request.form.get('budget', '500').strip()
    deadline = request.form.get('deadline', '16 декабря 2026').strip()
    password = request.form.get('password', '').strip()

    if not title:
        title = 'Тайный Санта'
    if not password:
        flash('Пароль администратора обязателен!', 'error')
        return redirect(url_for('new_room'))

    try:
        budget = int(budget)
    except ValueError:
        budget = 500

    code = generate_room_code()
    room = Room(
        code=code,
        title=title,
        budget=budget,
        deadline=deadline,
        admin_password=password
    )
    db.session.add(room)
    db.session.commit()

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
    participants_count = room.participants.count()
    participants = room.participants.order_by(Participant.created_at.desc()).all()

    return render_template('room.html', room=room,
                           participants_count=participants_count,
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
        if password == room.admin_password:
            session[admin_session_key(room.id)] = True
            flash('Вы вошли как администратор!', 'success')
            return redirect(url_for('room_home', room_code=room_code))
        else:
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

    name = request.form.get('name', '').strip()
    wishes = request.form.get('wishes', '').strip()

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


@app.route('/room/<room_code>/draw')
@admin_required
def draw(room_code):
    room = get_room(room_code)
    success, message = draw_names(room)
    if success:
        room.is_drawn = True
        db.session.commit()
        flash(f'✅ {message}', 'success')
        return redirect(url_for('codes', room_code=room_code))
    else:
        flash(message, 'error')
        return redirect(url_for('room_home', room_code=room_code))


@app.route('/room/<room_code>/redraw')
@admin_required
def redraw(room_code):
    room = get_room(room_code)
    if not room.is_drawn:
        flash('Сначала проведите первую жеребьевку!', 'error')
        return redirect(url_for('room_home', room_code=room_code))

    for p in room.participants.all():
        p.secret_code = None
        p.assigned_to = None
    db.session.commit()

    success, message = draw_names(room)
    if success:
        flash(f'🔄 Пережеребьевка проведена! {message}', 'success')
        return redirect(url_for('codes', room_code=room_code))
    else:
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

    if request.method == 'POST':
        code = request.form.get('code', '').strip().upper()
        show_wishes = request.form.get('show_wishes') == 'yes'

        if not code:
            flash('Введите код!', 'error')
        else:
            participant = Participant.query.filter_by(secret_code=code).first()
            if participant and participant.room_id == room.id:
                receiver = Participant.query.get(participant.assigned_to)
                result = {'giver': participant, 'receiver': receiver}
            else:
                flash('Неверный код!', 'error')

    return render_template('check.html', room=room, result=result, show_wishes=show_wishes)


@app.route('/room/<room_code>/participants')
def participants(room_code):
    room = get_room(room_code)
    if not room:
        flash('Комната не найдена!', 'error')
        return redirect(url_for('index'))

    is_admin = session.get(admin_session_key(room.id)) or session.get('super_admin')
    all_participants = room.participants.order_by(Participant.created_at).all()
    return render_template('participants.html', room=room, participants=all_participants, is_admin=is_admin)


@app.route('/room/<room_code>/reset')
@admin_required
def reset(room_code):
    room = get_room(room_code)
    Participant.query.filter_by(room_id=room.id).delete()
    CodeAttempt.query.filter_by(room_id=room.id).delete()
    room.is_drawn = False
    db.session.commit()
    flash('Комната сброшена!', 'info')
    return redirect(url_for('room_home', room_code=room_code))


@app.route('/room/<room_code>/delete', methods=['POST'])
@admin_required
def delete_room(room_code):
    room = get_room(room_code)
    if not room:
        flash('Комната не найдена!', 'error')
        return redirect(url_for('index'))

    room_title = room.title

    CodeAttempt.query.filter_by(room_id=room.id).delete()
    Participant.query.filter_by(room_id=room.id).delete()
    db.session.delete(room)
    db.session.commit()

    flash(f'Комната "{room_title}" полностью удалена!', 'success')
    return redirect(url_for('super_admin') if session.get('super_admin') else url_for('new_room'))


# ==================== ГЛАВНАЯ АДМИН-ПАНЕЛЬ ====================

@app.route('/admin')
def super_admin():
    if not session.get('super_admin'):
        return redirect(url_for('super_admin_login'))

    rooms = Room.query.order_by(Room.created_at.desc()).all()
    rooms_stats = []

    for room in rooms:
        participants_count = room.participants.count()
        rooms_stats.append({
            'room': room,
            'participants_count': participants_count,
            'is_drawn': room.is_drawn
        })

    return render_template('admin_panel.html', rooms_stats=rooms_stats)


@app.route('/admin/login', methods=['GET', 'POST'])
def super_admin_login():
    if request.method == 'POST':
        password = request.form.get('password', '')
        if password == SUPER_ADMIN_PASSWORD:
            session['super_admin'] = True
            flash('Вы вошли в главную админ-панель!', 'success')
            return redirect(url_for('super_admin'))
        else:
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


# Создание таблиц и вашей комнаты при запуске
with app.app_context():
    db.create_all()
    ensure_my_room()

if __name__ == '__main__':
    print("=" * 50)
    print("🎅 Тайный Санта 2026 - Multi-Room")
    print(f"Ваша комната: http://127.0.0.1:5000/room/{MY_ROOM_CODE}")
    print(f"Админ-панель:   http://127.0.0.1:5000/admin")
    print("=" * 50)
    app.run(debug=True, port=5000, host='0.0.0.0')