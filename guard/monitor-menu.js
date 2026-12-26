function TimentiDesktopMonitors({selected, select}) {
  const [inventory, setInventory] = Z.useState(null);
  const [busy, setBusy] = Z.useState(false);
  const [message, setMessage] = Z.useState('');
  const pending = Z.useRef(false);
  const request = Z.useRef(0);
  const [visible, setVisible] = Z.useState(false);
  const loading = Z.useRef(false);
  const last = Z.useRef('');

  function remember(data) {
    last.current = JSON.stringify(data);
    setInventory(data);
    select(data.mode, data.rotation ?? 0, data.projection);
  }

  function onOpenChange(open) {
    ++request.current;
    setVisible(open);
    if (open && !pending.current) {
      // The server rechecks the revision on selection. Keep the last
      // confirmed list visible while refreshing it over the video channel.
      if (last.current !== 'offline') setMessage('');
      void refresh();
    }
  }

  Z.useEffect(()=>{
    const poll=()=>{
      if (!document.hidden && !pending.current && !loading.current) void refresh();
    };
    // An MCP switch can change the HDMI orientation with this menu closed.
    if (!visible && !last.current) poll();
    const timer=setInterval(poll,visible ? 2000 : 3000);
    document.addEventListener('visibilitychange',poll);
    return ()=>{
      clearInterval(timer);
      document.removeEventListener('visibilitychange',poll);
    };
  },[visible]);

  async function refresh() {
    const serial = ++request.current;
    loading.current = serial;
    try {
      const result = await Cr.get('/guard/monitors/topology');
      if (request.current !== serial || pending.current) return;
      if (result.code !== 0 || !result.data) throw new Error();
      if (JSON.stringify(result.data) === last.current) return;
      setMessage('');
      remember(result.data);
    } catch {
      if (request.current !== serial || pending.current) return;
      if (last.current !== 'offline') {
        last.current = 'offline';
        setInventory({mode:null,monitors:[]});
      }
      setMessage('Нет связи с ПК. Проверьте питание, USB и запуск Portable KVM в Windows.');
    } finally {
      if (loading.current === serial) loading.current = false;
    }
  }

  async function choose(mode) {
    if (pending.current || mode === null) return;
    pending.current = true;
    ++request.current;
    setBusy(true);
    setMessage('Переключение HDMI…');
    try {
      VD();
      const payload = inventory?.revision ? {mode,revision:inventory.revision} : {mode};
      const result = await Cr.post('/guard/monitors/topology',payload);
      if (result.code !== 0 || !result.data) throw new Error();
      remember(result.data);
      const current = !payload.revision || payload.revision === result.data.revision;
      setMessage(current && result.data.mode === mode ? '' : 'Список дисплеев изменился. Выбери экран ещё раз.');
    } catch {
      setMessage('Windows не подтвердила переключение.');
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  const fallback = [{id:null,name:'Вход HDMI',hdmi:true}];
  const legacy = [1,2,3].map(id=>({id,name:'',hdmi:id===3}));
  const options = inventory
    ? (Array.isArray(inventory.monitors) ? (inventory.monitors.length ? inventory.monitors : fallback) : legacy)
    : [];
  const hint = message || (inventory?.reason === 'hdmi_duplicated'
    ? 'HDMI дублирует дисплей Windows. Для выбора нескольких экранов нужен режим «Расширить».'
    : inventory?.reason === 'hdmi_unidentified' ? 'Выход NanoKVM не определён. Доступен вход HDMI.' : '');
  const content = Q.jsxs('div', {
    className:'timenti-monitor-list',
    style:{display:'grid',gap:4,minWidth:190,maxWidth:'min(300px,78vw)',maxHeight:'min(440px,65vh)',overflowY:'auto'},
    children:[
      ...options.map(({id,name,hdmi}) => Q.jsxs('button',{
        type:'button', disabled:busy || id === null, className:'timenti-monitor-choice',
        'aria-pressed':selected===id,
        style:{display:'flex',alignItems:'center',justifyContent:'space-between',gap:10,textAlign:'left',borderRadius:8,padding:'9px 12px',minHeight:40,overflowWrap:'anywhere',background:selected===id?'rgba(130,130,130,.18)':undefined},
        onMouseDown:event=>event.preventDefault(),
        onClick:()=>void choose(id),
        onKeyDown:event=>{
          if(event.key!=='Enter'&&event.key!==' ')return;
          event.preventDefault();
          event.stopPropagation();
          if(id!==null) void choose(id);
        },
        onKeyUp:event=>event.stopPropagation(),
        children:[
          Q.jsxs('span',{className:'timenti-monitor-copy',children:[
            Q.jsx('span',{className:'timenti-monitor-name',children:(id===null?'':id+'. ')+(name||'Дисплей')}),
            hdmi&&id!==null&&Q.jsx('span',{className:'timenti-monitor-hdmi',style:{marginLeft:8,fontSize:11,opacity:.75},children:'HDMI'})
          ]}),
          selected===id&&Q.jsx('span',{className:'timenti-monitor-check','aria-hidden':true,children:'✓'})
        ]
      },id??'hdmi')),
      !inventory&&!hint&&Q.jsx('p',{className:'timenti-monitor-status',role:'status',children:'Определяю дисплеи…'}),
      hint&&Q.jsx('p',{className:'timenti-monitor-status',role:'status',children:hint})
    ]
  });
  return Q.jsx(VT,{
    title:'Мониторы HDMI', placement:'bottom', className:'timenti-monitor-trigger',
    icon:Q.jsx('span',{className:'timenti-monitor-icon','aria-label':'Мониторы HDMI',
      children:Q.jsx(TimentiMonitorIcon,{number:selected||1})}),
    onOpenChange, content
  });
}
