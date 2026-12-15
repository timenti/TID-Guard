import{makeFrame}from'./tid-shell.js';
import{r as e}from"./rolldown-runtime-hePW80VL.js";import{Tn as t,g as n,h as r,n as i,s as a,t as o,w as s}from"./useSession-BZ166Wm9.js";import{a as c}from"./LockOutlined-CXHrBD0E.js";import{t as l}from"./spin-BIs9Rsyk.js";import{WaitDial,a as RepeatField,o as QrField,i as u,n as d,r as f,t as p}from"./shared-CYXJ4iJB.js";import{t as m}from"./navigation-Bx1-Y9vP.js";var h=e(t(),1),g=a();
// The existing NanoKVM email, password and TOTP form stays in charge of sign-in.
const el=h.createElement;
const Frame=makeFrame(h);
function Portal({api,route,nav,state,form,submit,busy,setBusy,error,setError}){
  const [mode,setMode]=h.useState("signin");
  const [email,setEmail]=h.useState("");
  const [code,setCode]=h.useState("");
  const [hint,setHint]=h.useState("");
  const pending=mode==="pending"||state.guestWait===true;
  const [checking,setChecking]=h.useState(false);
  const retryAddress=h.useRef(null);
  const run=h.useRef(0);
  h.useEffect(()=>()=>{run.current++},[]);
  const change=m=>{setHint("");setError("");setMode(m)};
  const button=(label,cls,onClick,disabled=false)=>el('button',{className:cls,type:'button',onClick,disabled},label);
  const denied=()=>{setMode("guest");setCode("");setHint("Доступ запрещён.");setChecking(false);setBusy(false)};
  const ready=async()=>{
    await api.connect();
    await api.authCommand({type:"visit_ready"},["notice"])
  };
  async function begin(kind){
    if(busy||checking)return;
    const turn=++run.current;
    setChecking(true);setHint("");setError("");
    try{
      await ready();
      if(turn!==run.current)return;
      setChecking(false);
      if(kind==="signup"){form.resetFields();change("signup")}
      else await visit(null);
    }catch{if(turn===run.current)denied()}
  }
  const visit=async(address)=>{
    if(busy)return;
    const turn=++run.current;
    setBusy(true);setError("");setHint("");
    try{
      await api.connect();
      if(turn!==run.current)return;
      const snapshot=api.getSnapshot();
      if(!/^\d{6}$/.test(snapshot.visitCode)||snapshot.ownerSetup)throw Error();
      setCode(snapshot.visitCode);setMode("pending");
      if(address){
        setEmail(address)
        await api.authCommand({type:"visit",email:address,clock:true},["notice"])
        if(turn===run.current)setMode("password")
      }else await api.authCommand({type:"visit",clock:true},["authorized"],true)
    }catch(err){
      if(turn!==run.current)return;
      denied();
      if(err?.message?.includes('Время подтверждения')){
        retryAddress.current=address||null;
        setMode("expired");setHint("Время истекло");
      }
    }finally{if(turn===run.current)setBusy(false)}
  };
  function cancel(){
    ++run.current; api.close(); setBusy(false);setChecking(false);setCode("");change("signin");
    api.connect().catch(()=>setHint("Нет связи с NanoKVM. Повторите вход."))
  }
  async function enroll(data){
    if(busy)return;
    if(mode==="signup")return visit(data.email.trim());
    setBusy(true);setError("");setHint("");
    const turn=run.current;
    form.resetFields(["password","confirm","code"]);
    try{
      if(mode==="password"){
        await api.authCommand({type:"enroll_start",email,password:data.password,mode:"signup",intent:"panel_guest"},["mail"]);
        if(turn===run.current)setMode("mail")
      }else if(mode==="mail"){
        await api.confirmEnrollmentEmail(data.code);
        if(turn===run.current)setMode("totp")
      }else if(mode==="totp")await api.confirmEnrollmentTotp(data.code)
    }catch(err){
      if(turn===run.current)setHint(err.message||"Не удалось завершить регистрацию.")
    }finally{data.password=data.confirm=data.code="";if(turn===run.current)setBusy(false)}
  }
  const title={expired:"Время истекло",guest:"Гостевой доступ",pending:"Сверьте код",signup:"Гостевой аккаунт",password:"Задайте пароль",mail:"Проверьте почту",totp:"Аутентификатор",signin:"Вход в NanoKVM"}[mode];
  const sub={expired:"Подтверждение не получено за минуту.",guest:"",pending:"Сверьте код с владельцем.",signup:"Введите почту для регистрации.",password:"Придумайте уникальный пароль от 12 символов.",mail:"Введите код из письма на "+email,totp:"Подключите приложение-аутентификатор и введите первый код.",signin:"Управление удалённым компьютером"}[mode];
  const option=(kind,label,detail,icon)=>el('button',{type:'button',className:'tid-option',disabled:busy||checking,onClick:()=>begin(kind)},
    el('svg',{viewBox:"0 0 24 24",width:23,height:23,fill:"none",stroke:"currentColor",strokeWidth:1.55,strokeLinecap:"round"},el('path',{d:icon})),
    el('span',null,el('b',null,label),el('small',null,detail)),el('i',{'aria-hidden':true},'→'));
  return el(Frame,{screen:state.guestWait?'wait':mode,title:state.guestWait?'Подтверждение входа':title,
      description:state.guestWait?'Сверьте код с владельцем.':sub,
      online:['authorized','challenge','authenticating'].includes(state.state),
      error:hint||error||(mode==='signin'&&state.error),notice:mode==='signin'&&route.state?.notice},
        mode==='expired'?el('div',{className:'tid-options'},
          button('Запросить снова','nk-primary',()=>retryAddress.current?visit(retryAddress.current):begin('once'),busy||checking),
          button('Вернуться ко входу','nk-link',cancel)):
        mode==='guest'?el('div',{className:'tid-options','aria-busy':checking},
          option('once','Разовый доступ','На один сеанс','M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v5l3 2'),
          option('signup','Создать гостевой аккаунт','Для регулярного входа','M14 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M3 20v-1a6 5 0 0 1 6-5h2a6 5 0 0 1 6 5v1 M19 8v6 M16 11h6'),
          button('Вернуться ко входу','nk-link',cancel)):
        pending?el('div',null,
          el(WaitDial,{until:state.confirmEnd,code:state.guestWait?state.visitCode:code}),
          button("Отменить запрос","nk-other",cancel)):
        mode!=='signin'?el(c,{key:mode,form,onFinish:enroll,layout:"vertical",preserve:false,requiredMark:false,autoComplete:"off"},
          mode==="signup"&&el(f,{disabled:busy,label:"Почта гостя"}),
          mode==="password"&&el(h.Fragment,null,el(u,{disabled:busy,creating:true}),el(RepeatField,{disabled:busy})),
          mode==="totp"&&api.getAuthProgress()?.step==="totp"&&el(QrField,api.getAuthProgress()),
          ["mail","totp"].includes(mode)&&el(d,{disabled:busy,label:mode==="mail"?"Код из письма":"Код 2FA"}),
          el('button',{type:'submit',className:'nk-primary',disabled:busy},mode==="signup"?"Запросить регистрацию":"Продолжить"),
          button("Вернуться ко входу","nk-link",cancel)):
        state.ownerSetup?button("Настроить доступ","nk-primary",()=>nav('/setup')):
        el(h.Fragment,null,
          el(c,{form,onFinish:submit,layout:'vertical',requiredMark:false,autoComplete:'off'},
            el(f,{disabled:busy,label:'Почта'}),el(u,{disabled:busy}),el(d,{disabled:busy,label:'Код 2FA'}),
            el('button',{className:'nk-primary',type:'submit',disabled:busy||state.state==='connecting'},busy||state.state==='connecting'?'Подключение…':(error||state.error||'').includes('Время подтверждения')?'Войти снова':'Подключиться')),
          el('div',{className:'nk-help'},
            button("Забыли пароль?","",()=>{api.close();nav('/auth/reset-password')},busy),
            button("Нет доступа к 2FA?","",()=>{api.close();nav('/auth/recover-factor')},busy)),
          button("Запросить доступ","nk-other tid-request",()=>{form.resetFields();change("guest")},busy)))
}

var _=()=>{let e=n(),t=r(),a=o(),[_]=c.useForm(),[v,y]=(0,h.useState)(``),[b,x]=(0,h.useState)(!1);(0,h.useEffect)(()=>{let e=!0;return i.getAuthProgress()&&i.close(),i.connect().catch(t=>{e&&y(t instanceof Error?t.message:`Не удалось подключиться.`)}),()=>{e=!1}},[]),(0,h.useEffect)(()=>{a.state===`authorized`&&e(m(t.state?.returnTo),{replace:!0})},[a.state,e,t.state]);async function S(e){if(!b){x(!0),y(``),_.resetFields([`password`,`code`]);try{await i.authenticate(e.email,e.password,e.code)}catch(e){y(e instanceof Error?e.message:`Вход не выполнен.`)}finally{e.password=e.code=``,x(!1)}}}return el(Portal,{api:i,route:t,nav:e,state:a,form:_,submit:S,busy:b,setBusy:x,error:v,setError:y})
};export{_ as Login};
