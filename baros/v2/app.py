import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse
from fastapi import FastAPI, Request, Depends, HTTPException
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from fastapi.exceptions import RequestValidationError
from sqlalchemy import select, delete, func, text
from sqlalchemy.exc import IntegrityError
from ..config import FIRST_RUN_TOKEN, DATABASE_URL, COOKIE_SECURE
from ..db import Base, engine, SessionLocal, get_db
from ..models import Organization, Employee, Course, User
from ..security import hash_password, verify_password
from .models import *
from .domain import *
from .auth import (actor, owner, manager, tenant, rate, ip, make_session, COOKIE,
                   check_venue_permission, venue_permissions, lock_account,
                   revoke_recovery_links, current_recovery)
from .schemas import *
from . import ai

from .workspaces import manager_workspaces, migrate_memberships, router as workspaces_router

STATIC = Path(__file__).resolve().parent.parent/'static'/'v2'


@asynccontextmanager
async def lifespan(app):
    if DATABASE_URL.startswith('sqlite:'):
        path = DATABASE_URL.removeprefix('sqlite:///')
        if path != ':memory:': Path(path).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        migrate(db)
        migrate_memberships(db)
        for key in ['ai_quota_lock','maintenance_lock','auth_setup_lock','standard_catalog','standard_catalog_draft','public_pricing','legal_information','public_showcase']:
            if not db.get(Setting,key): db.add(Setting(key=key,value=''))
        db.commit()
        from .notifications import ensure_vapid
        ensure_vapid(db)
    stop = asyncio.Event()
    task = asyncio.create_task(ai.worker(stop)) if os.getenv('BAROS_WORKER','1') == '1' else None
    yield
    stop.set()
    if task:
        task.cancel()
        try: await task
        except asyncio.CancelledError: pass


app = FastAPI(title='BarOS', version='2.15.2', lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(GZipMiddleware,minimum_size=1024,compresslevel=5)
app.mount('/static/v2',StaticFiles(directory=STATIC),name='assets')


@app.middleware('http')
async def guard(request, call_next):
    if request.method not in {'GET','HEAD','OPTIONS'}:
        origin=request.headers.get('origin')
        if origin and urlparse(origin).netloc != request.headers.get('host'):
            return JSONResponse({'detail':'Запрос с другого сайта отклонён'},status_code=403)
        if request.headers.get('sec-fetch-site') == 'cross-site':
            return JSONResponse({'detail':'Запрос с другого сайта отклонён'},status_code=403)
        content_len=request.headers.get('content-length','0')
        try:
            if int(content_len) > 17*1024*1024: return JSONResponse({'detail':'Максимальный размер файла — 15 МБ'},status_code=413)
        except ValueError: return JSONResponse({'detail':'Некорректный запрос'},status_code=400)
        # Bodyless action endpoints (publish/archive/start exam) are valid; when a
        # body is present, require JSON everywhere except the multipart uploader.
        multipart = {'/api/sources','/api/growth/avatar','/api/media','/api/owner/showcase/logo',
                     '/api/packages/zip/preview','/api/packages/zip/import'}
        if request.url.path.startswith('/api/') and request.url.path not in multipart and int(content_len or 0) > 0 and 'application/json' not in request.headers.get('content-type',''):
            return JSONResponse({'detail':'Ожидается JSON'},status_code=415)
    response=await call_next(request)
    if request.url.path.startswith('/static/v2/') and request.url.path.endswith(('.js','.css')):
        response.headers['Cache-Control']='no-cache'
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Referrer-Policy']='no-referrer'
    response.headers['Permissions-Policy']='camera=(), microphone=(), geolocation=()'
    response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; worker-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
    if request.url.path.startswith('/api/') or 'text/html' in response.headers.get('content-type',''):
        response.headers['Cache-Control']='no-store'
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    fields=[]
    labels={'name':'Имя','title':'Название','login':'Логин','password':'Пароль','message':'Сообщение','response':'Ответ','code':'Код','description':'Описание','body':'Текст урока','prompt':'Вопрос','passing_score':'Проходной балл','quiz_size':'Количество вопросов','seat_limit':'Количество мест','days':'Срок доступа'}
    for e in exc.errors()[:8]:
        label=next((labels[x] for x in reversed(e['loc']) if x in labels),'Поле формы')
        kind=e['type'];ctx=e.get('ctx',{})
        reason=('не менее '+str(ctx['min_length'])+' символов') if kind=='string_too_short' else ('не более '+str(ctx['max_length'])+' символов') if kind=='string_too_long' else 'заполните поле' if kind=='missing' else 'проверьте значение'
        fields.append(label+': '+reason)
    return JSONResponse({'detail':'Проверьте заполнение полей', 'fields':fields},status_code=422)


@app.get('/health')
def health(db=Depends(get_db)):
    db.execute(text('SELECT 1'))
    return {'status':'ok','service':'baros','version':app.version}


@app.get('/api/public')
def public(db=Depends(get_db)):
    return {'positions':POSITIONS,'setup_required':not db.scalar(select(Account.id).limit(1)),
            'owner_recovery_configured':len(FIRST_RUN_TOKEN)>=24, 'version':app.version}


@app.post('/api/auth/setup')
def setup(data:SetupIn,request:Request,db=Depends(get_db)):
    rate(db,'setup:'+ip(request),5)
    require(FIRST_RUN_TOKEN and secrets.compare_digest(digest(data.token),digest(FIRST_RUN_TOKEN)),'Неверный ключ первоначальной настройки',403)
    db.execute(select(Setting).where(Setting.key=='auth_setup_lock').with_for_update()).first()
    require(not db.scalar(select(Account.id).limit(1)),'Владелец уже создан',409)
    a=Account(name=data.name,login=data.login.lower(),role='owner',password_hash=hash_password(data.password))
    db.add(a); db.flush()
    response=JSONResponse({'ok':True}); make_session(db,response,a); return response


@app.post('/api/auth/login')
def login(data:LoginIn,request:Request,db=Depends(get_db)):
    rate(db,'login:'+ip(request)+':'+data.login.lower(),12)
    rate(db,'login-ip:'+ip(request),80)
    # The lock also covers verification + session creation; an old-password
    # login cannot create a new session after a concurrent recovery.
    a=lock_account(db,login=data.login.lower())
    valid=verify_password(data.password,a.password_hash if a else hash_password('no-account-dummy'))
    require(a and a.active and valid,'Неверный логин или пароль',401)
    response=JSONResponse({'ok':True}); make_session(db,response,a); return response


@app.post('/api/auth/owner-recovery')
def recover_owner(data:OwnerRecoveryIn,request:Request,db=Depends(get_db)):
    rate(db,'owner-recovery:'+ip(request),5)
    require(len(FIRST_RUN_TOKEN)>=24,
            'Самостоятельное восстановление сейчас недоступно. Используйте другой способ восстановления доступа.',503)
    require(secrets.compare_digest(digest(data.token),digest(FIRST_RUN_TOKEN)),
            'Неверный ключ восстановления',403)
    # Lock the existing owner; an unauthenticated caller cannot choose a role or
    # account ID, and recovery never creates a new owner or replaces venue data.
    if db.get_bind().dialect.name=='sqlite':
        from sqlalchemy import update
        db.execute(update(Account).where(Account.role=='owner').values(password_hash=Account.password_hash)
                   .execution_options(synchronize_session=False))
    owners=db.scalars(select(Account).where(Account.role=='owner').order_by(Account.id).with_for_update()
                     .execution_options(populate_existing=True)).all()
    require(owners,'Кабинет владельца ещё не создан',409)
    account=owners[0] if len(owners)==1 else next((a for a in owners if a.login==data.login.lower()),None)
    require(account,'Несколько владельцев: укажите логин нужного кабинета',409)
    used=db.get(Setting,'owner_recovery_token_used')
    fingerprint=digest(FIRST_RUN_TOKEN)
    require(not used or not secrets.compare_digest(used.value,fingerprint),
            'Этот ключ уже использован. Для восстановления нужен новый ключ.',409)
    conflict=db.scalar(select(Account.id).where(Account.login==data.login.lower(),Account.id!=account.id))
    require(not conflict,'Этот логин занят. Придумайте другой.',409)
    account.login=data.login.lower()
    account.password_hash=hash_password(data.password)
    account.active=True
    db.execute(delete(LoginSession).where(LoginSession.account_id==account.id))
    revoke_recovery_links(db,account.id)
    if used: used.value=fingerprint
    else: db.add(Setting(key='owner_recovery_token_used',value=fingerprint))
    log(db,account,None,'Владелец восстановил доступ')
    response=JSONResponse({'ok':True,'login':account.login})
    make_session(db,response,account)
    return response


@app.post('/api/auth/join')
def join(data:JoinIn,request:Request,db=Depends(get_db)):
    rate(db,'join:'+ip(request),12)
    s=db.scalar(select(VenueSettings).where(VenueSettings.join_code==data.code.replace('-','').upper()).with_for_update())
    require(s and s.status=='active','Код не найден или регистрация закрыта',400)
    require(s.subscription_status in {'trial','active'} and (not s.paid_until or s.paid_until>now()),'Подписка заведения приостановлена',402)
    require(parse(s.permissions_json).get('employee_access',True),'Регистрация временно закрыта',403)
    count=db.scalar(select(func.count(Account.id)).where(Account.organization_id==s.organization_id,Account.role=='employee',Account.active==True)) or 0
    require(count<s.seat_limit,'Достигнут лимит сотрудников. Обратитесь к управляющему.',409)
    pos=positions(data.positions,False)
    require(not db.scalar(select(Account.id).where(Account.login==data.login.lower())),'Этот логин уже занят',409)
    e=Employee(organization_id=s.organization_id,name=data.name,position=pos[0],invite_token=secrets.token_urlsafe(32))
    db.add(e);db.flush()
    a=Account(organization_id=s.organization_id,employee_id=e.id,login=data.login.lower(),name=data.name,
              role='employee',password_hash=hash_password(data.password),positions_json=dump(pos))
    db.add(a)
    try: db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409,'Этот логин уже занят') from None
    ensure_enrollments(db,a)
    log(db,a,s.organization_id,'Сотрудник зарегистрировался')
    response=JSONResponse({'ok':True});make_session(db,response,a);return response


@app.get('/api/invites/{token}')
def invite_info(token:str,db=Depends(get_db)):
    invite=db.scalar(select(Invite).where(Invite.token_hash==digest(token),Invite.used_at.is_(None),Invite.expires_at>now()))
    require(invite,'Ссылка использована или истекла. Запросите новую у владельца.',404)
    if invite.kind=='recovery':
        account=db.get(Account,invite.account_id) if invite.account_id is not None else None
        require(account and account.active and account.role in {'manager','employee'} and
                account.organization_id==invite.organization_id and current_recovery(db,invite),
                'Ссылка использована или истекла. Запросите новую у владельца.',404)
    org=db.get(Organization,invite.organization_id)
    return {'organization':org.name,'kind':invite.kind}


@app.post('/api/invites/{token}')
def accept_invite(token:str,data:InviteIn,request:Request,db=Depends(get_db)):
    rate(db,'invite:'+ip(request),15)
    # Read only the routing fields first: every recovery writer locks the
    # account BEFORE the invite. Locking a token alone cannot serialize two
    # different links for the same account.
    token_hash=digest(token)
    hint=db.execute(select(Invite.kind,Invite.account_id).where(Invite.token_hash==token_hash)).first()
    require(hint,'Ссылка использована или истекла',410)
    a=None
    if hint.kind=='recovery':
        require(hint.account_id is not None,'Ссылка использована или истекла',410)
        a=lock_account(db,account_id=hint.account_id)
    elif db.get_bind().dialect.name=='sqlite':
        # Same single-use guarantee for ordinary invitations in local SQLite.
        from sqlalchemy import update
        db.execute(update(Invite).where(Invite.token_hash==token_hash).values(token_hash=Invite.token_hash)
                   .execution_options(synchronize_session=False))
    inv=db.scalar(select(Invite).where(Invite.token_hash==token_hash).with_for_update()
                  .execution_options(populate_existing=True))
    require(inv and not inv.used_at and inv.expires_at>now(),'Ссылка использована или истекла',410)
    require(settings(db,inv.organization_id).status not in {'suspended','archived'},'Заведение недоступно',403)
    secret=secrets.token_urlsafe(18)
    if inv.kind=='recovery':
        require(a and a.active and a.id==inv.account_id and a.role in {'manager','employee'} and
                a.organization_id==inv.organization_id,'Аккаунт недоступен',403)
        require(current_recovery(db,inv),'Ссылка использована или истекла',410)
        a.name=data.name;a.password_hash=hash_password(secret)
        db.execute(delete(LoginSession).where(LoginSession.account_id==a.id))
        # Mark the accepted link and every other outstanding recovery link in
        # the same transaction as the password/session changes.
        revoke_recovery_links(db,a.id)
    else:
        require(inv.kind=='manager','Ссылка использована или истекла',410)
        a=Account(organization_id=inv.organization_id,name=data.name,login='manager-'+secrets.token_hex(5),role='manager',password_hash=hash_password(secret))
        db.add(a);db.flush()
        db.add(VenueMembership(account_id=a.id, organization_id=inv.organization_id))
        db.get(Organization,inv.organization_id).name=data.organization
    if not inv.used_at:inv.used_at=now()
    log(db,a,inv.organization_id,'Приглашение принято',kind=inv.kind)
    response=JSONResponse({'ok':True,'login':a.login,'recovery_key':secret})
    make_session(db,response,a);return response


@app.post('/api/auth/logout')
def logout(request:Request,a=Depends(actor),db=Depends(get_db)):
    db.execute(delete(LoginSession).where(LoginSession.token_hash==digest(request.cookies.get(COOKIE,''))));db.commit()
    r=JSONResponse({'ok':True});r.delete_cookie(COOKIE);r.delete_cookie('baros_session');r.delete_cookie('baros_platform_session');return r


def account_data(a):
    return {'id':a.id,'name':a.name,'login':a.login,'role':a.role,'organization_id':a.organization_id,
            'positions':parse(a.positions_json,[]),'active':a.active,'permissions':parse(a.permissions_json),
            'created_at':iso(a.created_at),'last_seen_at':iso(a.last_seen_at)}


def venue_data(db,org,counts=None,venue_settings=None):
    s=venue_settings or settings(db,org.id)
    if counts is None:
        count=db.scalar(select(func.count(Account.id)).where(Account.organization_id==org.id,Account.role=='employee',Account.active==True)) or 0
        course_count=db.scalar(select(func.count(Course.id)).outerjoin(CoursePresentation)
            .where(Course.organization_id==org.id,CoursePresentation.deleted_at.is_(None))) or 0
    else: count,course_count=counts
    return {'id':org.id,'name':org.name,'join_code':s.join_code,'status':s.status,'plan':s.plan,
            'subscription_status':s.subscription_status,'paid_until':iso(s.paid_until),'seat_limit':s.seat_limit,
            'storage_limit_mb':s.storage_limit_mb,'ai_daily_limit':s.ai_daily_limit,'note':s.note,'permissions':parse(s.permissions_json),
            'employees':count,'courses':course_count,'expired':bool(s.paid_until and s.paid_until<now()),'created_at':iso(org.created_at)}


@app.get('/api/me')
def me(request:Request,a=Depends(actor),db=Depends(get_db)):
    if a.role=='employee': ensure_enrollments(db,a);db.commit()
    org=db.get(Organization,a.organization_id) if a.organization_id else None
    unread=db.scalar(select(func.count(Notice.id)).where(Notice.account_id==a.id,Notice.read==False)) or 0
    workspaces = manager_workspaces(db, a) if a.role == 'manager' else None
    if workspaces is not None and not any(v['id'] == a.organization_id and v['available'] for v in workspaces['venues']):
        org = None
    venue_info=venue_data(db,org) if org else None
    if venue_info and a.role=='employee':
        venue_info={key:venue_info[key] for key in ('id','name','status','subscription_status','paid_until','expired')}
    return {'account':account_data(a),'venue':venue_info,'csrf':request.state.csrf,
            **({'workspaces': workspaces} if workspaces is not None else {}),
            'positions':POSITIONS,'permissions':{k:v for k,v in PERMISSIONS.items() if not k.startswith('ai') or os.getenv('BAROS_AI_ENABLED','0')=='1'},'question_types':QTYPES,'unread':unread,'ai':ai.status() if a.role!='employee' else None}


@app.put('/api/profile')
def profile(data:ProfileIn,request:Request,a=Depends(actor),db=Depends(get_db)):
    a=lock_account(db,account_id=a.id)
    session_hash=digest(request.cookies.get(COOKIE,''))
    session=db.get(LoginSession,session_hash,populate_existing=True)
    require(a and a.active and session and session.account_id==a.id and session.expires_at>now(),
            'Войдите в аккаунт',401)
    a.name=data.name
    if data.new_password:
        require(verify_password(data.current_password,a.password_hash),'Текущий пароль указан неверно')
        require(len(data.new_password)>=10,'Новый пароль: минимум 10 символов')
        a.password_hash=hash_password(data.new_password)
        db.execute(delete(LoginSession).where(LoginSession.account_id==a.id,LoginSession.token_hash!=session_hash))
        revoke_recovery_links(db,a.id)
    if a.employee_id: db.get(Employee,a.employee_id).name=data.name
    db.commit();return {'ok':True}


@app.get('/api/venues')
def venues(a=Depends(actor),db=Depends(get_db)):
    owner(a)
    orgs=db.scalars(select(Organization).where(Organization.name!='__BAROS_PLATFORM__').order_by(Organization.id.desc())).all()
    ids=[o.id for o in orgs]
    if not ids:return []
    configs={s.organization_id:s for s in db.scalars(select(VenueSettings).where(VenueSettings.organization_id.in_(ids))).all()}
    staff_counts=dict(db.execute(select(Account.organization_id,func.count(Account.id)).where(Account.organization_id.in_(ids),Account.role=='employee',Account.active==True).group_by(Account.organization_id)).all())
    course_counts=dict(db.execute(select(Course.organization_id,func.count(Course.id)).outerjoin(CoursePresentation)
        .where(Course.organization_id.in_(ids),CoursePresentation.deleted_at.is_(None)).group_by(Course.organization_id)).all())
    return [venue_data(db,o,(staff_counts.get(o.id,0),course_counts.get(o.id,0)),configs.get(o.id)) for o in orgs]


@app.post('/api/venues')
def create_venue(data:VenueIn,a=Depends(actor),db=Depends(get_db)):
    owner(a)
    from .catalog import lock_state, install_snapshot
    catalog_state = parse(lock_state(db).value)
    org=Organization(name=data.name);db.add(org);db.flush()
    s=settings(db,org.id);s.plan=data.plan;s.seat_limit=data.seat_limit;s.paid_until=now()+timedelta(days=data.days)
    install_snapshot(db,org.id,catalog_state,a)
    log(db,a,org.id,'Создано заведение',name=org.name)
    db.commit();return venue_data(db,org)


@app.put('/api/venues/{org_id}')
def edit_venue(org_id:int,data:VenueUpdate,a=Depends(actor),db=Depends(get_db)):
    owner(a);org=db.get(Organization,org_id);require(org,'Заведение не найдено',404)
    s=settings(db,org_id);org.name=data.name
    for key in ['status','plan','subscription_status','seat_limit','storage_limit_mb','ai_daily_limit','note']: setattr(s,key,getattr(data,key))
    s.paid_until=naive_utc(data.paid_until) if data.paid_until else None
    require(set(data.permissions)<=set(PERMISSIONS)|{'employee_access','manager_access','exports_access'},'Неизвестное разрешение')
    s.permissions_json=dump(data.permissions)
    log(db,a,org_id,'Изменены доступ и подписка',status=s.status,plan=s.plan,paid_until=iso(s.paid_until))
    db.commit();return venue_data(db,org)


@app.post('/api/venues/{org_id}/invite')
def create_invite(org_id:int,a=Depends(actor),db=Depends(get_db)):
    owner(a);require(db.get(Organization,org_id),'Заведение не найдено',404)
    token=secrets.token_urlsafe(32)
    db.add(Invite(organization_id=org_id,token_hash=digest(token),expires_at=now()+timedelta(hours=72)))
    log(db,a,org_id,'Создано приглашение управляющего');db.commit()
    return {'url':'/invite/'+token,'expires_in_hours':72}


@app.post('/api/venue/code')
def rotate_code(request:Request,a=Depends(actor),db=Depends(get_db)):
    oid=manager(request,db,a,'employees_manage',True);s=settings(db,oid);s.join_code=code()
    log(db,a,oid,'Обновлён код присоединения');db.commit();return {'code':s.join_code}


@app.get('/api/venue')
def venue(request:Request,a=Depends(actor),db=Depends(get_db)):
    oid=manager(request,db,a)
    result = venue_data(db, db.get(Organization, oid))
    if a.role == 'manager':
        result['permissions'] = venue_permissions(db, a, oid, set(PERMISSIONS) | {'exports_access'})
        if a.organization_id != oid:
            result.pop('note', None)
    return result


@app.get('/api/staff')
def staff(request:Request,a=Depends(actor),db=Depends(get_db)):
    oid=manager(request,db,a)
    accounts=db.scalars(select(Account).where(Account.organization_id==oid).order_by(Account.name)).all()
    stats=learner_stats_many(db,[e for e in accounts if e.role=='employee'],ensure=True)
    result=[]
    for employee in accounts:
        item=account_data(employee)
        if employee.role=='employee':item['stats']=stats[employee.id]
        result.append(item)
    db.commit();return result


@app.put('/api/staff/{account_id}')
def edit_staff(account_id:int,data:StaffIn,request:Request,a=Depends(actor),db=Depends(get_db)):
    oid=manager(request,db,a,'employees_manage',True)
    employee=lock_account(db,account_id=account_id,organization_id=oid);require(employee,'Сотрудник не найден',404)
    require(employee.role=='employee' or a.role=='owner','Управляющий может изменять только сотрудников',403)
    require(employee.role!='owner','Нельзя изменять владельца',403)
    if data.active and not employee.active and employee.role=='employee':
        s=db.scalar(select(VenueSettings).where(VenueSettings.organization_id==oid).with_for_update())
        count=db.scalar(select(func.count(Account.id)).where(Account.organization_id==oid,Account.role=='employee',Account.active==True)) or 0
        require(count<s.seat_limit,'Достигнут лимит сотрудников',409)
    employee.name=data.name;employee.active=data.active
    if employee.role=='employee':
        employee.positions_json=dump(positions(data.positions,False))
        if employee.employee_id:
            old=db.get(Employee,employee.employee_id);old.position=data.positions[0];old.name=data.name;old.active=data.active
    else:
        require(set(data.permissions)<=set(PERMISSIONS),'Неизвестное разрешение')
        employee.permissions_json=dump(data.permissions)
    if not data.active:
        db.execute(delete(LoginSession).where(LoginSession.account_id==employee.id))
        revoke_recovery_links(db,employee.id)
    ensure_enrollments(db,employee)
    log(db,a,oid,'Изменён сотрудник',account_id=employee.id,active=employee.active,positions=parse(employee.positions_json,[]))
    db.commit();return account_data(employee)


@app.post('/api/staff/{account_id}/recovery')
def staff_recovery(account_id:int,request:Request,a=Depends(actor),db=Depends(get_db)):
    oid=manager(request,db,a,'employees_manage',True)
    target=lock_account(db,account_id=account_id,organization_id=oid);require(target,'Аккаунт не найден',404)
    require(target.role=='employee' or a.role=='owner','Только владелец восстанавливает доступ управляющего',403)
    require(target.role!='owner' and target.active,'Недоступное действие',403)
    token=secrets.token_urlsafe(32)
    revoke_recovery_links(db,target.id)
    db.add(Invite(organization_id=oid,account_id=target.id,kind='recovery',token_hash=digest(token),expires_at=now()+timedelta(hours=24)))
    log(db,a,oid,'Создана ссылка восстановления',account_id=target.id);db.commit();return {'url':'/invite/'+token}


@app.get('/api/staff/{account_id}/history')
def staff_history(account_id:int,request:Request,a=Depends(actor),db=Depends(get_db)):
    oid=manager(request,db,a);target=db.get(Account,account_id)
    require(target and target.organization_id==oid and target.role=='employee','Сотрудник не найден',404)
    return history_data(db,target)


def history_data(db,a):
    rows=[]
    exams=[exam for exam in exams_for(db,a) if exam.result_json!=INTERRUPTED_EXAM]
    revisions={r.id:r for r in db.scalars(select(CourseRevision).where(CourseRevision.id.in_({e.revision_id for e in exams}))).all()} if exams else {}
    for exam in exams:
        rev=revisions[exam.revision_id];data=parse(rev.payload)
        rows.append({'id':exam.id,'title':data['title'],'version':rev.version,'started_at':iso(exam.started_at),
                     'finished_at':iso(exam.finished_at),'result':parse(exam.result_json) if exam.finished_at else None})
    return rows


@app.get('/api/audit')
def audit_events(request:Request,a=Depends(actor),db=Depends(get_db)):
    owner(a)
    oid=request.headers.get('x-organization-id')
    q=select(Event).order_by(Event.id.desc()).limit(150)
    if oid and oid.isdigit(): q=select(Event).where(Event.organization_id==int(oid)).order_by(Event.id.desc()).limit(150)
    return [{'id':e.id,'at':iso(e.created_at),'actor':e.actor_name,'action':e.action,'details':parse(e.details),'organization_id':e.organization_id} for e in db.scalars(q).all()]


@app.get('/api/notices')
def notices(a=Depends(actor),db=Depends(get_db)):
    return [{'id':n.id,'title':n.title,'body':n.body,'url':n.url,'read':n.read,'at':iso(n.created_at)} for n in db.scalars(select(Notice).where(Notice.account_id==a.id).order_by(Notice.id.desc()).limit(100)).all()]


@app.post('/api/notices/read')
def notice_read(a=Depends(actor),db=Depends(get_db)):
    from sqlalchemy import update
    db.execute(update(Notice).where(Notice.account_id==a.id,Notice.read.is_(False)).values(read=True))
    db.commit()
    return {'ok':True,'unread':notice_count(db,a.id)}


def notice_count(db, account_id):
    return db.scalar(select(func.count(Notice.id)).where(Notice.account_id==account_id,Notice.read.is_(False))) or 0


@app.get('/api/notices/count')
def unread_notices(a=Depends(actor),db=Depends(get_db)):
    return {'unread':notice_count(db,a.id)}


@app.post('/api/notices/{nid}/read')
def mark_notice(nid:int,a=Depends(actor),db=Depends(get_db)):
    row=db.get(Notice,nid)
    require(row and row.account_id==a.id,'Уведомление не найдено',404)
    row.read=True
    db.commit()
    return {'ok':True,'unread':notice_count(db,a.id)}


@app.get('/api/export')
def export(request:Request,a=Depends(actor),db=Depends(get_db)):
    import csv,io
    oid=manager(request,db,a)
    check_venue_permission(db,a,oid,'exports_access')
    out=io.StringIO();writer=csv.writer(out,delimiter=';')
    writer.writerow(['Сотрудник','Логин','Должности','Назначено','Пройдено тестов','Успешных курсов','Попыток','Средний балл','Среднее время (сек)','Просрочено','Назначений обучения','Завершено обучения','Готовность, %','Письменных тестов назначено','Письменных тестов проверено','Письменных тестов на проверке'])
    employees=db.scalars(select(Account).where(Account.organization_id==oid,Account.role=='employee')).all()
    stats=learner_stats_many(db,employees)
    for e in employees:
        s=stats[e.id]
        values=[e.name,e.login,', '.join(POSITIONS.get(p,p) for p in parse(e.positions_json,[])),s['assigned'],s['completed'],s['passed'],s['attempts'],s['average_score'],s['average_seconds'],s['overdue'],s['learning_total'],s['learning_completed'],s['learning_percent'],s['written_assigned'],s['written_completed'],s['written_pending_review']]
        writer.writerow([("'"+str(v)) if str(v).lstrip().startswith(('=','+','-','@')) else v for v in values])
    log(db,a,oid,'Экспортирован отчёт сотрудников');db.commit()
    return Response(out.getvalue().encode('utf-8-sig'),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="baros-report.csv"'})


# Register only the new API. Legacy vulnerable assessment routes are not mounted.
from .drafts import router as drafts_router
app.include_router(drafts_router)
from .content import router as content_router
from .learning import router as learning_router
from .notifications import router as push_router
from .shifts import router as shifts_router
from .games import router as games_router
from .growth import router as growth_router
from .mentor import router as mentor_router
from .packages import router as packages_router
from .analytics import router as analytics_router
app.include_router(analytics_router)
app.include_router(workspaces_router)
from .reports import router as reports_router
from .catalog import router as catalog_router
app.include_router(catalog_router)
app.include_router(reports_router)
app.include_router(packages_router)
from .bulk_packages import router as bulk_packages_router
app.include_router(bulk_packages_router)
from .role_exams import router as role_exams_router
app.include_router(role_exams_router)
from .stop_list import router as stop_list_router
app.include_router(stop_list_router)
app.include_router(mentor_router)
app.include_router(growth_router)
app.include_router(content_router);app.include_router(learning_router);app.include_router(push_router);app.include_router(shifts_router);app.include_router(games_router)


@app.get('/manifest.webmanifest')
def manifest():
    return JSONResponse({'id':'/','name':'BarOS — академия команды','short_name':'BarOS','lang':'ru','start_url':'/app','scope':'/',
                         'display':'standalone','background_color':'#f7f7fb','theme_color':'#5b47d6',
                         'icons':[{'src':f'/static/v2/icon-{s}.png','sizes':f'{s}x{s}','type':'image/png','purpose':'any maskable'} for s in [192,512]],
                         'shortcuts':[{'name':'Стоп-лист','url':'/app/stop-list'},{'name':'Мои смены','url':'/app/shifts'},{'name':'Моё обучение','url':'/app/learning'},{'name':'Уведомления','url':'/app/notices'}]},
                        media_type='application/manifest+json')


@app.get('/sw.js')
def sw():return FileResponse(STATIC/'sw.js',media_type='application/javascript',headers={'Cache-Control':'no-cache','Service-Worker-Allowed':'/'})
@app.get('/favicon.ico')
def favicon():return FileResponse(STATIC/'icon-192.png')
@app.get('/robots.txt')
def robots():return Response('User-agent: *\nDisallow: /\n',media_type='text/plain')
from .support import router as support_router
app.include_router(support_router)
from .pricing import router as pricing_router
app.include_router(pricing_router)
from .media import router as media_router
app.include_router(media_router)
from .autobuild import router as autobuild_router
app.include_router(autobuild_router)
from .legal import router as legal_router
app.include_router(legal_router)

from .showcase import router as showcase_router
app.include_router(showcase_router)

@app.get('/api/{path:path}')
def missing_api(path:str):raise HTTPException(404,'Метод не найден')
@app.get('/baros-vault',include_in_schema=False)
def recovery_shortcut():return RedirectResponse('/owner-recovery',status_code=307,headers={'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow'})

@app.get('/{path:path}')
def shell(path:str):return FileResponse(STATIC/'index.html')
