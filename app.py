from flask import Flask, render_template, request, redirect, url_for, flash, session
from flask_sqlalchemy import SQLAlchemy
import random
import string
import os
from datetime import datetime, timedelta
from functools import wraps

app = Flask(__name__)

app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'secret-santa-2026-super-secret-key')
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', '')

database_url = os.environ.get('DATABASE_URL')
if database_url:
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql://", 1)
    if database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg2://", 1)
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

class Participant(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    wishes = db.Column(db.Text, default='')
    secret_code = db.Column(db.String(20), unique=True, nullable=True)
    assigned_to = db.Column(db.Integer, db.ForeignKey('participant.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    assigned_participant = db.relationship('Participant', remote_side=[id], backref='givers')


class Game(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), default='Тайный Санта 2026')
    budget = db.Column(db.Integer, default=500)
    deadline = db.Column(db.String(50), default='16 декабря 2026')
    is_drawn = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class CodeAttempt(db.Model):
    """Лог попыток ввода кода для защиты от перебора"""
    id = db.Column(db.Integer, primary_key=True)
    ip_address = db.Column(db.String(50), nullable=False)
    attempted_at = db.Column(db.DateTime, default=datetime.utcnow)
    success = db.Column(db.Boolean, default=False)


# ==================== ЗАЩИТА АДМИНКИ ====================

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not ADMIN_PASSWORD:
            return f(*args, **kwargs)
        if session.get('admin_logged_in'):
            return f(*args, **kwargs)
        return redirect(url_for('admin_login', next=request.url))

    return decorated


# ==================== ЗАЩИТА ОТ ПЕРЕБОРА КОДОВ ====================

def check_rate_limit():
    """Проверяет, не превышен ли лимит попыток (5 в час)"""
    ip = request.remote_addr
    one_hour_ago = datetime.utcnow() - timedelta(hours=1)
    attempts = CodeAttempt.query.filter(
        CodeAttempt.ip_address == ip,
        CodeAttempt.attempted_at > one_hour_ago
    ).count()
    return attempts < 5


def log_attempt(success):
    """Записывает попытку ввода кода"""
    attempt = CodeAttempt(
        ip_address=request.remote_addr,
        success=success
    )
    db.session.add(attempt)
    db.session.commit()


# ==================== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ====================

def generate_secret_code():
    chars = string.ascii_uppercase + string.digits
    chars = chars.replace('O', '').replace('0', '').replace('I', '').replace('1', '').replace('L', '')
    while True:
        code = ''.join(random.choice(chars) for _ in range(8))
        if not Participant.query.filter_by(secret_code=code).first():
            return code


def draw_names():
    participants = Participant.query.all()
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
            return True, f"Жеребьевка успешно проведена для {len(participants)} участников!"
    return False, "Не удалось провести жеребьевку. Попробуйте еще раз."


# ==================== МАРШРУТЫ ====================

@app.route('/')
def index():
    game = Game.query.first()
    if not game:
        game = Game()
        db.session.add(game)
        db.session.commit()
    participants_count = Participant.query.count()
    participants = Participant.query.order_by(Participant.created_at.desc()).all()
    return render_template('index.html', game=game,
                           participants_count=participants_count,
                           participants=participants)


@app.route('/admin-login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'POST':
        password = request.form.get('password', '')
        next_url = request.form.get('next', url_for('index'))
        if password == ADMIN_PASSWORD:
            session['admin_logged_in'] = True
            flash('Вы вошли как администратор!', 'success')
            return redirect(next_url)
        else:
            flash('Неверный пароль!', 'error')
    return render_template('admin_login.html', next_url=request.args.get('next', url_for('index')))


@app.route('/admin-logout')
def admin_logout():
    session.pop('admin_logged_in', None)
    flash('Вы вышли из админки.', 'info')
    return redirect(url_for('index'))


@app.route('/add', methods=['POST'])
@admin_required
def add_participant():
    name = request.form.get('name', '').strip()
    wishes = request.form.get('wishes', '').strip()
    if not name:
        flash('Введите имя участника!', 'error')
        return redirect(url_for('index'))
    existing = Participant.query.filter_by(name=name).first()
    if existing:
        flash(f'Участник с именем "{name}" уже существует!', 'error')
        return redirect(url_for('index'))
    participant = Participant(name=name, wishes=wishes)
    db.session.add(participant)
    db.session.commit()
    flash(f'Участник "{name}" добавлен!', 'success')
    return redirect(url_for('index'))


@app.route('/remove/<int:participant_id>', methods=['POST'])
@admin_required
def remove_participant(participant_id):
    participant = Participant.query.get_or_404(participant_id)
    name = participant.name
    db.session.delete(participant)
    db.session.commit()
    flash(f'Участник "{name}" удален.', 'info')
    return redirect(url_for('index'))


@app.route('/draw')
@admin_required
def draw():
    game = Game.query.first()
    success, message = draw_names()
    if success:
        game.is_drawn = True
        db.session.commit()
        flash(message, 'success')
        return redirect(url_for('codes'))
    else:
        flash(message, 'error')
        return redirect(url_for('index'))


@app.route('/codes')
@admin_required
def codes():
    participants = Participant.query.all()
    return render_template('codes.html', participants=participants)


@app.route('/check', methods=['GET', 'POST'])
def check():
    result = None
    show_wishes = False

    if request.method == 'POST':
        code = request.form.get('code', '').strip().upper()
        show_wishes = request.form.get('show_wishes') == 'yes'

        if not code:
            flash('Введите секретный код!', 'error')
        else:
            # Проверяем лимит попыток
            if not check_rate_limit():
                flash('Слишком много попыток. Попробуйте через час.', 'error')
                return render_template('check.html', result=None, show_wishes=False)

            participant = Participant.query.filter_by(secret_code=code).first()
            if participant:
                log_attempt(True)
                receiver = Participant.query.get(participant.assigned_to)
                result = {'giver': participant, 'receiver': receiver}
            else:
                log_attempt(False)
                flash('Неверный код! Проверьте правильность ввода.', 'error')

    return render_template('check.html', result=result, show_wishes=show_wishes)


@app.route('/participants')
def participants():
    all_participants = Participant.query.order_by(Participant.created_at).all()
    return render_template('participants.html', participants=all_participants)


@app.route('/reset')
@admin_required
def reset():
    Participant.query.delete()
    CodeAttempt.query.delete()
    game = Game.query.first()
    if game:
        game.is_drawn = False
    db.session.commit()
    flash('Игра сброшена. Можно начинать заново!', 'info')
    return redirect(url_for('index'))


with app.app_context():
    db.create_all()

if __name__ == '__main__':
    print("=" * 50)
    print("🎅 Тайный Санта 2026")
    print("Сервер запущен: http://127.0.0.1:5000")
    print("=" * 50)
    app.run(debug=True, port=5000, host='0.0.0.0')