import os
import time
import uuid
import shutil
import hashlib
from datetime import datetime, date
from typing import Optional
from fastapi import FastAPI, Request, Form, Depends, HTTPException, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from sqlalchemy import create_engine, Column, Integer, String, Text, Boolean, ForeignKey, DateTime, or_, and_, text
from sqlalchemy.orm import declarative_base, sessionmaker, Session, relationship

os.makedirs("uploads", exist_ok=True)

SQLALCHEMY_DATABASE_URL = "sqlite:///./meetup.db"
engine = create_engine(SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, index=True)
    password_hash = Column(String)
    birth_date = Column(String)
    bio = Column(Text, default="")
    photo_url = Column(String, default="")

    @property
    def age(self) -> int:
        bdate = datetime.strptime(self.birth_date, "%Y-%m-%d").date()
        today = date.today()
        return today.year - bdate.year - ((today.month, today.day) < (bdate.month, bdate.day))


class Plan(Base):
    __tablename__ = "plans"
    id = Column(Integer, primary_key=True, index=True)
    author_id = Column(Integer, ForeignKey("users.id"))
    title = Column(String)
    category = Column(String)
    location = Column(String)
    plan_date = Column(String)
    plan_time = Column(String)
    description = Column(Text)
    is_promoted = Column(Boolean, default=False)

    author = relationship("User")
    responses = relationship("ResponseItem", back_populates="plan")


class ResponseItem(Base):
    __tablename__ = "responses"
    id = Column(Integer, primary_key=True, index=True)
    plan_id = Column(Integer, ForeignKey("plans.id"))
    participant_id = Column(Integer, ForeignKey("users.id"))

    status = Column(String, default="Ожидает решения")
    is_original_time = Column(Boolean, default=True)
    alt_time_1 = Column(String, nullable=True)
    alt_time_2 = Column(String, nullable=True)
    selected_time = Column(String, nullable=True)

    plan = relationship("Plan", back_populates="responses")
    participant = relationship("User")


class Message(Base):
    __tablename__ = "messages"
    id = Column(Integer, primary_key=True, index=True)
    response_id = Column(Integer, ForeignKey("responses.id"))
    sender_id = Column(Integer, ForeignKey("users.id"))
    text = Column(Text)
    created_at = Column(DateTime, default=datetime.now)

    sender = relationship("User")


class Block(Base):
    __tablename__ = "blocks"
    id = Column(Integer, primary_key=True, index=True)
    blocker_id = Column(Integer, ForeignKey("users.id"))
    blocked_id = Column(Integer, ForeignKey("users.id"))

    blocked_user = relationship("User", foreign_keys=[blocked_id])


Base.metadata.create_all(bind=engine)

with engine.connect() as conn:
    try:
        conn.execute(text("ALTER TABLE users ADD COLUMN photo_url VARCHAR DEFAULT ''"))
        conn.commit()
    except Exception:
        pass

app = FastAPI(title="Давай встретимся")
app.add_middleware(SessionMiddleware, secret_key="meetup_session_secret_key")
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")
templates = Jinja2Templates(directory="templates")
templates.env.cache = None

typing_status = {}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def hash_pwd(pwd: str) -> str:
    return hashlib.sha256(pwd.encode()).hexdigest()


def save_uploaded_photo(photo: Optional[UploadFile]) -> str:
    if not photo or not photo.filename:
        return ""
    ext = os.path.splitext(photo.filename)[1].lower()
    if ext not in [".jpg", ".jpeg", ".png", ".webp", ".gif"]:
        return ""
    filename = f"{uuid.uuid4().hex}{ext}"
    filepath = os.path.join("uploads", filename)
    with open(filepath, "wb") as buffer:
        shutil.copyfileobj(photo.file, buffer)
    return f"/uploads/{filename}"


def get_current_user(request: Request, db: Session) -> Optional[User]:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    return db.query(User).filter(User.id == user_id).first()


def is_blocked(db: Session, user1_id: int, user2_id: int) -> bool:
    return db.query(Block).filter(
        or_(
            and_(Block.blocker_id == user1_id, Block.blocked_id == user2_id),
            and_(Block.blocker_id == user2_id, Block.blocked_id == user1_id)
        )
    ).first() is not None


def has_blocked_target(db: Session, blocker_id: int, target_id: int) -> bool:
    return db.query(Block).filter(
        Block.blocker_id == blocker_id,
        Block.blocked_id == target_id
    ).first() is not None


def get_pending_count(db: Session, user_id: int) -> int:
    author_pending = db.query(ResponseItem).join(Plan).filter(
        Plan.author_id == user_id,
        ResponseItem.status == "Ожидает решения",
        ResponseItem.selected_time.is_(None)
    ).count()
    participant_pending = db.query(ResponseItem).filter(
        ResponseItem.participant_id == user_id,
        ResponseItem.status == "Ожидает решения",
        ResponseItem.is_original_time == False,
        ResponseItem.selected_time.isnot(None)
    ).count()
    return author_pending + participant_pending


@app.get("/auth", response_class=HTMLResponse)
def auth_page(request: Request, error: str = ""):
    return templates.TemplateResponse(request, "auth.html", {"error": error, "pending_count": 0})


@app.post("/register")
def register(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    birth_date: str = Form(...),
    bio: str = Form(""),
    photo: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db)
):
    bdate = datetime.strptime(birth_date, "%Y-%m-%d").date()
    today = date.today()
    age = today.year - bdate.year - ((today.month, today.day) < (bdate.month, bdate.day))
    if age < 18:
        return RedirectResponse(url="/auth?error=Регистрация+разрешена+только+с+18+лет", status_code=303)

    if db.query(User).filter(User.username == username).first():
        return RedirectResponse(url="/auth?error=Логин+уже+занят", status_code=303)

    photo_url = save_uploaded_photo(photo)
    user = User(username=username, password_hash=hash_pwd(password), birth_date=birth_date, bio=bio, photo_url=photo_url)
    db.add(user)
    db.commit()
    db.refresh(user)
    request.session["user_id"] = user.id
    return RedirectResponse(url="/", status_code=303)


@app.post("/login")
def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db)
):
    user = db.query(User).filter(User.username == username, User.password_hash == hash_pwd(password)).first()
    if not user:
        return RedirectResponse(url="/auth?error=Неверный+логин+или+пароль", status_code=303)
    request.session["user_id"] = user.id
    return RedirectResponse(url="/", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/auth", status_code=303)


@app.get("/", response_class=HTMLResponse)
def index(request: Request, category: str = "", plan_date: str = "", db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/auth", status_code=303)

    query = db.query(Plan)
    if category:
        query = query.filter(Plan.category == category)
    if plan_date:
        query = query.filter(Plan.plan_date == plan_date)

    plans = query.order_by(Plan.is_promoted.desc(), Plan.id.desc()).all()
    return templates.TemplateResponse(request, "index.html", {
        "user": user, "plans": plans,
        "selected_category": category, "selected_date": plan_date,
        "pending_count": get_pending_count(db, user.id)
    })


@app.get("/plans/new", response_class=HTMLResponse)
def new_plan_page(request: Request, error: str = "", db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/auth", status_code=303)
    return templates.TemplateResponse(request, "create_plan.html", {
        "user": user, "error": error, "today": date.today().isoformat(),
        "pending_count": get_pending_count(db, user.id)
    })


@app.post("/plans/new")
def create_plan(
    request: Request,
    title: str = Form(...),
    category: str = Form(...),
    location: str = Form(...),
    plan_date: str = Form(...),
    plan_time: str = Form(...),
    description: str = Form(...),
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/auth", status_code=303)

    pdate = datetime.strptime(plan_date, "%Y-%m-%d").date()
    if pdate < date.today():
        return RedirectResponse(url="/plans/new?error=Нельзя+выбрать+дату+в+прошлом", status_code=303)

    plan = Plan(
        author_id=user.id, title=title, category=category,
        location=location, plan_date=plan_date, plan_time=plan_time, description=description
    )
    db.add(plan)
    db.commit()
    return RedirectResponse(url="/", status_code=303)


@app.post("/plans/{plan_id}/promote")
def promote_plan(plan_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    plan = db.query(Plan).filter(Plan.id == plan_id).first()
    if not user or not plan or plan.author_id != user.id:
        raise HTTPException(status_code=403, detail="Нет прав")
    plan.is_promoted = True
    db.commit()
    return RedirectResponse(url="/profile", status_code=303)


@app.post("/plans/{plan_id}/delete")
def delete_plan(plan_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    plan = db.query(Plan).filter(Plan.id == plan_id).first()
    if not user or not plan or plan.author_id != user.id:
        raise HTTPException(status_code=403, detail="Нет прав на удаление")

    responses = db.query(ResponseItem).filter(ResponseItem.plan_id == plan.id).all()
    for r in responses:
        db.query(Message).filter(Message.response_id == r.id).delete()
        db.delete(r)

    db.delete(plan)
    db.commit()
    return RedirectResponse(url="/profile", status_code=303)


@app.get("/plans/{plan_id}", response_class=HTMLResponse)
def plan_detail(plan_id: int, request: Request, error: str = "", db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/auth", status_code=303)
    plan = db.query(Plan).filter(Plan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="План не найден")

    blocked = is_blocked(db, user.id, plan.author_id)
    existing_resp = db.query(ResponseItem).filter(
        ResponseItem.plan_id == plan_id, ResponseItem.participant_id == user.id
    ).first()

    return templates.TemplateResponse(request, "plan_detail.html", {
        "user": user, "plan": plan,
        "blocked": blocked, "existing_resp": existing_resp, "error": error,
        "pending_count": get_pending_count(db, user.id)
    })


@app.post("/plans/{plan_id}/respond")
def respond_to_plan(
    plan_id: int,
    request: Request,
    time_choice: str = Form(...),
    alt_time_1: str = Form(""),
    alt_time_2: str = Form(""),
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    plan = db.query(Plan).filter(Plan.id == plan_id).first()
    if not user or not plan:
        raise HTTPException(status_code=404)

    if plan.author_id == user.id:
        raise HTTPException(status_code=400, detail="Нельзя откликнуться на собственный план")

    if is_blocked(db, user.id, plan.author_id):
        raise HTTPException(status_code=403, detail="Действие недоступно из-за блокировки")

    if time_choice == "original":
        resp = ResponseItem(
            plan_id=plan.id, participant_id=user.id,
            is_original_time=True, selected_time=None
        )
    else:
        if not alt_time_1.strip():
            return RedirectResponse(url=f"/plans/{plan_id}?error=Укажите+хотя+бы+один+вариант+времени", status_code=303)
        resp = ResponseItem(
            plan_id=plan.id, participant_id=user.id,
            is_original_time=False,
            alt_time_1=alt_time_1.strip(),
            alt_time_2=alt_time_2.strip() if alt_time_2.strip() else None
        )

    db.add(resp)
    db.commit()
    return RedirectResponse(url="/profile", status_code=303)


@app.get("/profile", response_class=HTMLResponse)
def profile_page(request: Request, saved: str = "", db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/auth", status_code=303)

    my_plans = db.query(Plan).filter(Plan.author_id == user.id).order_by(Plan.id.desc()).all()
    incoming_responses = db.query(ResponseItem).join(Plan).filter(Plan.author_id == user.id).order_by(ResponseItem.id.desc()).all()
    my_responses = db.query(ResponseItem).filter(ResponseItem.participant_id == user.id).order_by(ResponseItem.id.desc()).all()
    blocked_list = db.query(Block).filter(Block.blocker_id == user.id).all()

    return templates.TemplateResponse(request, "profile.html", {
        "user": user,
        "my_plans": my_plans,
        "incoming_responses": incoming_responses,
        "my_responses": my_responses,
        "blocked_list": blocked_list,
        "saved": saved,
        "pending_count": get_pending_count(db, user.id)
    })


@app.post("/profile/update")
def update_profile(
    request: Request,
    bio: str = Form(""),
    photo: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/auth", status_code=303)
    user.bio = bio.strip()
    new_photo_url = save_uploaded_photo(photo)
    if new_photo_url:
        user.photo_url = new_photo_url
    db.commit()
    return RedirectResponse(url="/profile?saved=1", status_code=303)


@app.post("/responses/{resp_id}/author_action")
def author_action(
    resp_id: int,
    request: Request,
    action: str = Form(...),
    chosen_time: str = Form(""),
    db: Session = Depends(get_db)
):
    user = get_current_user(request, db)
    resp = db.query(ResponseItem).filter(ResponseItem.id == resp_id).first()
    if not user or not resp or resp.plan.author_id != user.id:
        raise HTTPException(status_code=403, detail="Только автор плана может выполнить это действие")

    if action == "reject":
        resp.status = "Отклонена"
    elif action == "accept_original" and resp.is_original_time:
        resp.selected_time = resp.plan.plan_time
        resp.status = "Подтверждена"
    elif action == "select_alt" and not resp.is_original_time:
        if chosen_time not in [resp.alt_time_1, resp.alt_time_2]:
            raise HTTPException(status_code=400, detail="Некорректный выбор времени")
        resp.selected_time = chosen_time
        resp.status = "Ожидает решения"

    db.commit()
    return RedirectResponse(url="/profile", status_code=303)


@app.post("/responses/{resp_id}/confirm_alt")
def confirm_alt(resp_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    resp = db.query(ResponseItem).filter(ResponseItem.id == resp_id).first()
    if not user or not resp or resp.participant_id != user.id:
        raise HTTPException(status_code=403, detail="Нет прав на подтверждение")

    if resp.selected_time and resp.status == "Ожидает решения":
        resp.status = "Подтверждена"
        db.commit()
    return RedirectResponse(url="/profile", status_code=303)


@app.post("/responses/{resp_id}/cancel")
def cancel_meeting(resp_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    resp = db.query(ResponseItem).filter(ResponseItem.id == resp_id).first()
    if not user or not resp or user.id not in [resp.participant_id, resp.plan.author_id]:
        raise HTTPException(status_code=403)

    resp.status = "Отменена"
    db.commit()
    return RedirectResponse(url="/profile", status_code=303)


@app.get("/chat/{resp_id}", response_class=HTMLResponse)
def chat_page(resp_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/auth", status_code=303)

    resp = db.query(ResponseItem).filter(ResponseItem.id == resp_id).first()
    if not resp or user.id not in [resp.participant_id, resp.plan.author_id]:
        raise HTTPException(status_code=403, detail="Доступ к чату запрещен")

    if resp.status == "Ожидает решения" or resp.status == "Отклонена":
        raise HTTPException(status_code=403, detail="Чат недоступен до подтверждения встречи")

    other_user = resp.participant if user.id == resp.plan.author_id else resp.plan.author
    blocked = is_blocked(db, user.id, other_user.id)
    i_blocked = has_blocked_target(db, user.id, other_user.id)
    can_send = (resp.status == "Подтверждена") and not blocked

    messages = db.query(Message).filter(Message.response_id == resp_id).order_by(Message.id.asc()).all()

    return templates.TemplateResponse(request, "chat.html", {
        "user": user, "resp": resp,
        "other_user": other_user, "messages": messages,
        "blocked": blocked, "i_blocked": i_blocked, "can_send": can_send,
        "pending_count": get_pending_count(db, user.id)
    })


@app.post("/api/chat/{resp_id}/typing")
def set_typing_api(resp_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401)
    typing_status[(resp_id, user.id)] = time.time()
    return JSONResponse({"ok": True})


@app.get("/api/chat/{resp_id}/messages")
def get_chat_messages_api(resp_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    resp = db.query(ResponseItem).filter(ResponseItem.id == resp_id).first()
    if not user or not resp or user.id not in [resp.participant_id, resp.plan.author_id]:
        raise HTTPException(status_code=403)

    other_user = resp.participant if user.id == resp.plan.author_id else resp.plan.author
    blocked = is_blocked(db, user.id, other_user.id)
    messages = db.query(Message).filter(Message.response_id == resp_id).order_by(Message.id.asc()).all()

    last_typed = typing_status.get((resp_id, other_user.id), 0)
    is_other_typing = (time.time() - last_typed) < 3.5 and not blocked and resp.status == "Подтверждена"

    return JSONResponse({
        "status": resp.status,
        "blocked": blocked,
        "is_typing": is_other_typing,
        "other_name": other_user.username,
        "messages": [
            {
                "id": m.id,
                "sender_id": m.sender_id,
                "sender_name": m.sender.username,
                "text": m.text,
                "time": m.created_at.strftime("%H:%M")
            }
            for m in messages
        ]
    })


@app.post("/chat/{resp_id}/send")
def send_message(resp_id: int, request: Request, text: str = Form(...), db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    resp = db.query(ResponseItem).filter(ResponseItem.id == resp_id).first()
    if not user or not resp or user.id not in [resp.participant_id, resp.plan.author_id]:
        raise HTTPException(status_code=403)

    other_user_id = resp.participant_id if user.id == resp.plan.author_id else resp.plan.author_id

    if resp.status != "Подтверждена":
        raise HTTPException(status_code=403, detail="Встреча не подтверждена или отменена")
    if is_blocked(db, user.id, other_user_id):
        raise HTTPException(status_code=403, detail="Отправка сообщений запрещена из-за блокировки")

    if text.strip():
        msg = Message(response_id=resp.id, sender_id=user.id, text=text.strip())
        db.add(msg)
        db.commit()
        typing_status[(resp_id, user.id)] = 0

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JSONResponse({"ok": True})
    return RedirectResponse(url=f"/chat/{resp_id}", status_code=303)


@app.post("/chat/message/{msg_id}/edit")
def edit_message(msg_id: int, request: Request, text: str = Form(...), db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    msg = db.query(Message).filter(Message.id == msg_id).first()
    if not user or not msg or msg.sender_id != user.id:
        raise HTTPException(status_code=403, detail="Можно редактировать только свои сообщения")

    resp = db.query(ResponseItem).filter(ResponseItem.id == msg.response_id).first()
    other_id = resp.participant_id if user.id == resp.plan.author_id else resp.plan.author_id
    if resp.status != "Подтверждена" or is_blocked(db, user.id, other_id):
        raise HTTPException(status_code=403, detail="Чат недоступен")

    if text.strip():
        msg.text = text.strip()
        db.commit()
    return JSONResponse({"ok": True})


@app.post("/chat/message/{msg_id}/delete")
def delete_message(msg_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    msg = db.query(Message).filter(Message.id == msg_id).first()
    if not user or not msg or msg.sender_id != user.id:
        raise HTTPException(status_code=403, detail="Можно удалять только свои сообщения")

    resp = db.query(ResponseItem).filter(ResponseItem.id == msg.response_id).first()
    other_id = resp.participant_id if user.id == resp.plan.author_id else resp.plan.author_id
    if resp.status != "Подтверждена" or is_blocked(db, user.id, other_id):
        raise HTTPException(status_code=403, detail="Чат недоступен")

    db.delete(msg)
    db.commit()
    return JSONResponse({"ok": True})


@app.post("/block/{target_id}")
def block_user(target_id: int, request: Request, redirect_to: str = Form("/profile"), db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user or user.id == target_id:
        raise HTTPException(status_code=400)

    if not has_blocked_target(db, user.id, target_id):
        blk = Block(blocker_id=user.id, blocked_id=target_id)
        db.add(blk)
        db.commit()
    return RedirectResponse(url=redirect_to, status_code=303)


@app.post("/unblock/{target_id}")
def unblock_user(target_id: int, request: Request, redirect_to: str = Form("/profile"), db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401)

    blk = db.query(Block).filter(Block.blocker_id == user.id, Block.blocked_id == target_id).first()
    if blk:
        db.delete(blk)
        db.commit()
    return RedirectResponse(url=redirect_to, status_code=303)
