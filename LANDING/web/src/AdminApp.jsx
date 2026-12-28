import { useEffect, useState } from 'react';
import { apiJSON, faNum } from './lib/api.js';

const ROLE_LABELS = { admin: 'مدیر', editor: 'ویرایشگر', viewer: 'بیننده' };
const RANK = { viewer: 1, editor: 2, admin: 3 };

// ---------------------------------------------------------------- primitives
function Switch({ checked, onChange, label }) {
  return (
    <label className="switch">
      <input type="checkbox" checked={!!checked} onChange={(e) => onChange(e.target.checked)} />
      <span className="track" />
      {label}
    </label>
  );
}

function useToast() {
  const [msg, setMsg] = useState(null);
  const show = (text, ok = true) => {
    setMsg({ text, ok });
    if (ok) setTimeout(() => setMsg((m) => (m?.text === text ? null : m)), 2600);
  };
  const node = <p className={`admin-toast ${msg ? (msg.ok ? 'ok' : 'err') : ''}`} role="status">{msg?.text || ''}</p>;
  return { show, node };
}

async function fileToDataUrl(file) {
  return new Promise((res, rej) => {
    const r = new FileReader();
    r.onload = () => res(r.result);
    r.onerror = rej;
    r.readAsDataURL(file);
  });
}

// ---------------------------------------------------------------- login
function Login({ onDone }) {
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setErr('');
    const fd = Object.fromEntries(new FormData(e.target).entries());
    try {
      const r = await apiJSON('/api/admin/login', 'POST', fd);
      onDone({ user: r.user, role: r.role });
    } catch {
      setErr('نام کاربری یا رمز عبور نادرست است.');
    } finally { setBusy(false); }
  };
  return (
    <div className="login-screen">
      <form className="login-card" onSubmit={submit}>
        <div className="login-brand">
          <span className="brand-cube" aria-hidden="true" />
          <h1>پنل مدیریت هربی</h1>
        </div>
        <label>نام کاربری<input name="user" autoComplete="username" required /></label>
        <label>رمز عبور<input name="password" type="password" autoComplete="current-password" required /></label>
        <button className="btn btn-primary" disabled={busy}>{busy ? '…' : 'ورود'}</button>
        {err && <p className="form-status err">{err}</p>}
        <a className="back-link" href="/">← بازگشت به سایت</a>
      </form>
    </div>
  );
}

// ---------------------------------------------------------------- field
function Field({ def, value, onChange }) {
  const cls = def.wide ? 'wide' : '';
  if (def.type === 'textarea') {
    return <label className={cls}>{def.label}<textarea value={value ?? ''} onChange={(e) => onChange(e.target.value)} /></label>;
  }
  if (def.type === 'select') {
    return (
      <label className={cls}>{def.label}
        <select value={value ?? ''} onChange={(e) => onChange(e.target.value)}>
          {def.options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </label>
    );
  }
  if (def.type === 'range') {
    return (
      <label className={cls}>{def.label}
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <input type="range" min="0" max="100" value={value ?? 0} onChange={(e) => onChange(Number(e.target.value))} />
          <span className="progress-pill">{faNum(value ?? 0)}٪</span>
        </div>
      </label>
    );
  }
  if (def.type === 'checkbox') {
    return <div className={cls} style={{ alignSelf: 'end' }}><Switch checked={value} onChange={onChange} label={def.label} /></div>;
  }
  if (def.type === 'lines') {
    const text = Array.isArray(value) ? value.join('\n') : (value || '');
    return <label className={cls}>{def.label}<textarea value={text} onChange={(e) => onChange(e.target.value.split('\n').map((x) => x.trim()).filter(Boolean))} placeholder="هر خط یک مورد" /></label>;
  }
  if (def.type === 'pairs') {
    const text = Array.isArray(value) ? value.map((x) => `${x.cmd} | ${x.desc}`).join('\n') : '';
    return (
      <label className={cls}>{def.label}
        <textarea value={text} placeholder="هر خط: دستور | توضیح"
          onChange={(e) => onChange(e.target.value.split('\n').map((line) => {
            const [cmd, ...rest] = line.split('|');
            return { cmd: (cmd || '').trim(), desc: rest.join('|').trim() };
          }).filter((x) => x.cmd))} />
      </label>
    );
  }
  if (def.type === 'number') {
    return <label className={cls}>{def.label}<input type="number" value={value ?? 0} onChange={(e) => onChange(Number(e.target.value) || 0)} /></label>;
  }
  if (def.type === 'image') {
    return <ImageField def={def} value={value} onChange={onChange} />;
  }
  return <label className={cls}>{def.label}<input value={value ?? ''} onChange={(e) => onChange(e.target.value)} /></label>;
}

function ImageField({ def, value, onChange }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const pick = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy(true); setErr('');
    try {
      const dataUrl = await fileToDataUrl(file);
      const r = await apiJSON('/api/admin/upload', 'POST', { filename: file.name, dataUrl });
      onChange(r.url);
    } catch (ex) {
      setErr(ex.message === 'too_large' ? 'حجم تصویر زیاد است' : 'بارگذاری ناموفق');
    } finally { setBusy(false); }
  };
  return (
    <label className="wide">{def.label}
      <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
        {value ? <img src={value} alt="" style={{ width: 72, height: 72, objectFit: 'cover', borderRadius: 12, border: '1px solid var(--border)' }} /> : null}
        <input type="file" accept="image/*" onChange={pick} disabled={busy} />
        {value ? <button type="button" className="btn btn-ghost btn-sm" onClick={() => onChange('')}>حذف تصویر</button> : null}
        {busy && <span className="muted">…</span>}
        {err && <span className="pill warn">{err}</span>}
      </div>
    </label>
  );
}

// ---------------------------------------------------------------- collection panel
function CollectionPanel({ title, hint, path, fields, blank, data, canEdit, reload, toast }) {
  const [items, setItems] = useState(data);
  useEffect(() => { setItems(data); }, [data]);

  const update = (idx, key, val) => setItems((arr) => arr.map((it, i) => (i === idx ? { ...it, [key]: val } : it)));
  const save = async (it) => {
    const payload = {};
    for (const f of fields) payload[f.key] = it[f.key];
    try {
      if (it.id) await apiJSON(`${path}/${it.id}`, 'PUT', payload);
      else await apiJSON(path, 'POST', payload);
      toast('ذخیره شد ✅'); await reload();
    } catch (e) { toast('خطا: ' + e.message, false); }
  };
  const remove = async (it) => {
    if (!it.id) { setItems((arr) => arr.filter((x) => x !== it)); return; }
    if (!confirm('حذف شود؟')) return;
    try { await apiJSON(`${path}/${it.id}`, 'DELETE'); toast('حذف شد'); await reload(); }
    catch (e) { toast('خطا: ' + e.message, false); }
  };
  const add = () => setItems((arr) => [{ ...blank }, ...arr]);

  return (
    <section className="panel active">
      {hint && <p className="hint">{hint}</p>}
      {canEdit && <button className="btn btn-primary btn-sm" style={{ marginBottom: 14 }} onClick={add}>+ افزودن</button>}
      <div className="list">
        {items.map((it, idx) => (
          <div className="card" key={it.id || `new-${idx}`}>
            <div className="form-grid" style={{ marginBottom: 4 }}>
              {fields.map((f) => <Field key={f.key} def={f} value={it[f.key]} onChange={(v) => update(idx, f.key, v)} />)}
            </div>
            {canEdit && (
              <div className="card-actions">
                <button className="btn btn-primary btn-sm" onClick={() => save(it)}>ذخیره</button>
                <button className="btn btn-danger btn-sm" onClick={() => remove(it)}>حذف</button>
              </div>
            )}
          </div>
        ))}
      </div>
      {!items.length && <p className="muted">موردی نیست.</p>}
    </section>
  );
}

// ---------------------------------------------------------------- panels
function ContentPanel({ data, canEdit, reload, toast }) {
  const LABELS = {
    brand: 'نام برند (فارسی)', brand_latin: 'نام برند (لاتین)', hero_badge: 'برچسب هیرو', hero_title: 'تیتر هیرو',
    hero_subtitle: 'زیرتیتر هیرو', hero_cta_primary: 'دکمهٔ اصلی', hero_cta_secondary: 'دکمهٔ دوم', hero_note: 'یادداشت هیرو',
    footer_about: 'دربارهٔ فوتر', meta_title: 'عنوان متا', meta_description: 'توضیح متا', theme_color: 'رنگ تم',
    footer_links: 'لینک‌های فوتر (JSON)',
  };
  const [form, setForm] = useState(data.content || {});
  useEffect(() => { setForm(data.content || {}); }, [data]);
  const save = async () => {
    try { await apiJSON('/api/admin/content', 'PUT', { content: form }); toast('محتوا ذخیره شد ✅'); await reload(); }
    catch (e) { toast('خطا: ' + e.message, false); }
  };
  const keys = Object.keys(form);
  return (
    <section className="panel active">
      <p className="hint">متن‌های اصلی صفحهٔ لندینگ. تغییرات بلافاصله روی سایت اعمال می‌شود.</p>
      <div className="form-grid">
        {keys.map((k) => {
          const long = String(form[k] || '').length > 70 || ['hero_subtitle', 'meta_description', 'footer_about', 'footer_links'].includes(k);
          return <Field key={k} def={{ key: k, label: LABELS[k] || k, type: long ? 'textarea' : 'text', wide: long }} value={form[k]} onChange={(v) => setForm((f) => ({ ...f, [k]: v }))} />;
        })}
      </div>
      {canEdit && <button className="btn btn-primary" onClick={save}>ذخیرهٔ محتوا</button>}
    </section>
  );
}

function SectionsPanel({ data, canEdit, reload, toast }) {
  const [items, setItems] = useState(data.sections || []);
  useEffect(() => { setItems(data.sections || []); }, [data]);
  const save = async () => {
    try { await apiJSON('/api/admin/sections', 'PUT', { sections: items.map((s) => ({ id: s.id, enabled: !!s.enabled, sort: Number(s.sort) || 0 })) }); toast('بخش‌ها ذخیره شد ✅'); await reload(); }
    catch (e) { toast('خطا: ' + e.message, false); }
  };
  return (
    <section className="panel active">
      <p className="hint">روشن/خاموش کردن بخش‌ها و ترتیب نمایش (عدد کوچک‌تر = بالاتر).</p>
      <div className="list">
        {items.map((s, i) => (
          <div className="card" key={s.id}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
              <strong>{s.title}</strong>
              <Switch checked={s.enabled} onChange={(v) => setItems((a) => a.map((x, j) => (j === i ? { ...x, enabled: v ? 1 : 0 } : x)))} label="" />
            </div>
            <label>ترتیب نمایش<input type="number" value={s.sort} onChange={(e) => setItems((a) => a.map((x, j) => (j === i ? { ...x, sort: Number(e.target.value) || 0 } : x)))} /></label>
          </div>
        ))}
      </div>
      {canEdit && <button className="btn btn-primary" onClick={save}>ذخیرهٔ بخش‌ها</button>}
    </section>
  );
}

function VisitorsPanel() {
  const [d, setD] = useState(null);
  useEffect(() => { apiJSON('/api/admin/visitors').then((r) => setD(r.data)).catch(() => {}); }, []);
  if (!d) return <section className="panel active"><p className="muted">در حال بارگذاری…</p></section>;
  const max = Math.max(1, ...d.daily.map((x) => x.c));
  return (
    <section className="panel active">
      <div className="kpi-grid">
        <div className="kpi"><b>{faNum(d.total)}</b><span>بازدید کل</span></div>
        <div className="kpi"><b>{faNum(d.unique)}</b><span>یکتا</span></div>
        <div className="kpi"><b>{faNum(d.today)}</b><span>امروز</span></div>
      </div>
      <div className="chart-card"><h3>روند بازدید (۳۰ روز)</h3>
        <div className="bar-chart">{d.daily.map((x, i) => <div className="bar" key={i} style={{ height: `${(x.c / max) * 100}%` }} data-l={x.d} data-v={x.c} />)}</div>
      </div>
      <div className="two-col">
        <div className="chart-card"><h3>منبع ورودی</h3>
          <div className="mini-list">{d.referrers.map((r, i) => <div className="mini-row" key={i}><span>{r.r}</span><b>{faNum(r.c)}</b></div>)}</div>
        </div>
        <div className="chart-card"><h3>دستگاه</h3>
          <div className="mini-list">{d.ua.map((r, i) => <div className="mini-row" key={i}><span>{r.k === 'mobile' ? 'موبایل' : 'دسکتاپ'}</span><b>{faNum(r.c)}</b></div>)}</div>
        </div>
      </div>
      <div className="chart-card"><h3>آخرین بازدیدها</h3>
        <div className="mini-list">{d.recent.slice(0, 30).map((r, i) => <div className="mini-row" key={i}><span>{r.path}</span><span className="muted">{r.referrer || 'direct'}</span><b>{new Date(r.created_at).toLocaleString('fa-IR')}</b></div>)}</div>
      </div>
    </section>
  );
}

function LeadsPanel() {
  const [rows, setRows] = useState([]);
  useEffect(() => { apiJSON('/api/admin/leads').then((r) => setRows(r.data)).catch(() => {}); }, []);
  return (
    <section className="panel active">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, gap: 12, flexWrap: 'wrap' }}>
        <p className="hint" style={{ margin: 0 }}>درخواست‌های فرم تماس لندینگ.</p>
        <a className="btn btn-ghost btn-sm" href="/api/admin/leads.csv">⬇ خروجی CSV</a>
      </div>
      <div className="list">
        {rows.map((l) => (
          <div className="card" key={l.id}>
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
              <strong>{l.name}</strong><span className="pill">{new Date(l.created_at).toLocaleString('fa-IR')}</span>
            </div>
            <div className="mini-row"><span>راه ارتباط</span><b>{l.contact}</b></div>
            {l.message && <p style={{ color: 'var(--text-dim)', margin: '4px 0 0' }}>{l.message}</p>}
          </div>
        ))}
        {!rows.length && <p className="muted">هنوز درخواستی ثبت نشده است.</p>}
      </div>
    </section>
  );
}

function UsersPanel({ canAdmin, reload, toast }) {
  const [users, setUsers] = useState([]);
  const [form, setForm] = useState({ username: '', password: '', role: 'editor' });
  const load = () => apiJSON('/api/admin/users').then((r) => setUsers(r.data)).catch(() => {});
  useEffect(() => { load(); }, []);
  const add = async () => {
    if (!form.username || !form.password) { toast('نام کاربری و رمز لازم است', false); return; }
    try { await apiJSON('/api/admin/users', 'POST', form); toast('کاربر ساخته شد ✅'); setForm({ username: '', password: '', role: 'editor' }); load(); }
    catch (e) { toast('خطا: ' + (e.message === 'exists' ? 'نام کاربری تکراری است' : e.message), false); }
  };
  const upd = async (u, patch) => {
    try { await apiJSON(`/api/admin/users/${u.id}`, 'PUT', patch); toast('به‌روزرسانی شد ✅'); load(); }
    catch (e) { toast('خطا: ' + e.message, false); }
  };
  const del = async (u) => {
    if (!confirm('کاربر حذف شود؟')) return;
    try { await apiJSON(`/api/admin/users/${u.id}`, 'DELETE'); toast('حذف شد'); load(); }
    catch (e) { toast('خطا: ' + e.message, false); }
  };
  return (
    <section className="panel active">
      <p className="hint">کاربران پنل و نقش‌ها (RBAC). نقش «مدیر» دسترسی کامل دارد؛ «ویرایشگر» محتوا را تغییر می‌دهد؛ «بیننده» فقط مشاهده می‌کند.</p>
      {canAdmin && (
        <div className="card" style={{ marginBottom: 16 }}>
          <div className="form-grid" style={{ marginBottom: 4 }}>
            <label>نام کاربری<input value={form.username} onChange={(e) => setForm((f) => ({ ...f, username: e.target.value }))} /></label>
            <label>رمز عبور<input type="password" value={form.password} onChange={(e) => setForm((f) => ({ ...f, password: e.target.value }))} /></label>
            <label>نقش
              <select value={form.role} onChange={(e) => setForm((f) => ({ ...f, role: e.target.value }))}>
                <option value="editor">ویرایشگر</option><option value="admin">مدیر</option><option value="viewer">بیننده</option>
              </select>
            </label>
          </div>
          <div className="card-actions"><button className="btn btn-primary btn-sm" onClick={add}>+ افزودن کاربر</button></div>
        </div>
      )}
      <div className="list">
        {users.map((u) => (
          <div className="card" key={u.id}>
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
              <strong>{u.username}</strong>
              <span className={`pill ${u.active ? 'ok' : 'muted'}`}>{u.active ? 'فعال' : 'غیرفعال'}</span>
            </div>
            <div className="card-row three">
              <label>نقش
                <select value={u.role} disabled={!canAdmin} onChange={(e) => upd(u, { role: e.target.value })}>
                  {Object.entries(ROLE_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
              <label>فعال‌بودن<Switch checked={u.active} onChange={(v) => canAdmin && upd(u, { active: v })} label="" /></label>
              <label>تاریخ ساخت<input value={new Date(u.created_at).toLocaleDateString('fa-IR')} readOnly /></label>
            </div>
            {canAdmin && <div className="card-actions"><button className="btn btn-danger btn-sm" onClick={() => del(u)}>حذف</button></div>}
          </div>
        ))}
        {!users.length && <p className="muted">کاربر دیتابیسی وجود ندارد — فقط ادمینِ .env فعال است.</p>}
      </div>
    </section>
  );
}

function LogPanel() {
  const [rows, setRows] = useState([]);
  useEffect(() => { apiJSON('/api/admin/log').then((r) => setRows(r.data)).catch(() => {}); }, []);
  return (
    <section className="panel active">
      <div className="list">
        {rows.map((l, i) => <div className="mini-row" key={i}><span>{l.action}</span><span className="muted">{l.detail}</span><b>{new Date(l.created_at).toLocaleString('fa-IR')}</b></div>)}
        {!rows.length && <p className="muted">خالی</p>}
      </div>
    </section>
  );
}

function SettingsPanel({ data, canEdit, canAdmin, reload, toast }) {
  const [form, setForm] = useState(data.settings || {});
  useEffect(() => { setForm(data.settings || {}); }, [data]);
  const keys = Object.keys(form).filter((k) => k !== 'seeded');
  const save = async () => {
    try { await apiJSON('/api/admin/settings', 'PUT', { settings: form }); toast('تنظیمات ذخیره شد ✅'); await reload(); }
    catch (e) { toast('خطا: ' + e.message, false); }
  };
  const reseed = async () => {
    if (!confirm('همهٔ محتوای لندینگ به حالت اولیه بازمی‌گردد. مطمئنید؟')) return;
    try { await apiJSON('/api/admin/reseed', 'POST', {}); toast('بازنشانی شد ✅'); await reload(); }
    catch (e) { toast('خطا: ' + e.message, false); }
  };
  return (
    <section className="panel active">
      <p className="hint">تنظیمات عمومی لندینگ.</p>
      <div className="form-grid">
        {keys.map((k) => <Field key={k} def={{ key: k, label: k, type: 'text' }} value={form[k]} onChange={(v) => setForm((f) => ({ ...f, [k]: v }))} />)}
      </div>
      <div className="row-actions">
        {canEdit && <button className="btn btn-primary" onClick={save}>ذخیرهٔ تنظیمات</button>}
        {canAdmin && <button className="btn btn-danger" onClick={reseed}>بازنشانی محتوا به پیش‌فرض</button>}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- dashboard
const TABS = [
  { key: 'content', label: '📝 محتوا' },
  { key: 'sections', label: '🧩 بخش‌ها' },
  { key: 'roadmap', label: '🧭 رودمپ' },
  { key: 'plans', label: '💳 پلن‌ها' },
  { key: 'features', label: '✨ ویژگی‌ها' },
  { key: 'visitors', label: '📊 بازدیدکنندگان' },
  { key: 'leads', label: '📮 لیدها' },
  { key: 'users', label: '👤 کاربران', adminOnly: true },
  { key: 'log', label: '🧾 لاگ' },
  { key: 'settings', label: '⚙️ تنظیمات' },
];

const ROADMAP_FIELDS = [
  { key: 'title', label: 'عنوان' },
  { key: 'sort', label: 'ترتیب', type: 'number' },
  { key: 'description', label: 'توضیح', type: 'textarea', wide: true },
  { key: 'status', label: 'وضعیت', type: 'select', options: [['done', 'انجام‌شده'], ['in_progress', 'در حال انجام'], ['planned', 'برنامه‌ریزی‌شده']] },
  { key: 'progress', label: 'درصد پیشرفت', type: 'range', wide: true },
];
const PLAN_FIELDS = [
  { key: 'name', label: 'نام پلن' },
  { key: 'price', label: 'قیمت' },
  { key: 'period', label: 'بازه' },
  { key: 'accent', label: 'رنگ', type: 'select', options: [['blue', 'blue'], ['cyan', 'cyan'], ['violet', 'violet'], ['slate', 'slate']] },
  { key: 'sort', label: 'ترتیب', type: 'number' },
  { key: 'features', label: 'ویژگی‌ها (هر خط یک مورد)', type: 'lines', wide: true },
  { key: 'image', label: 'تصویر پلن', type: 'image' },
  { key: 'highlighted', label: 'پیشنهادی', type: 'checkbox' },
  { key: 'active', label: 'فعال', type: 'checkbox' },
];
const FEATURE_FIELDS = [
  { key: 'title', label: 'عنوان' },
  { key: 'category', label: 'دسته' },
  { key: 'icon', label: 'آیکن (ایموجی)' },
  { key: 'sort', label: 'ترتیب', type: 'number' },
  { key: 'description', label: 'توضیح', type: 'textarea', wide: true },
  { key: 'image', label: 'تصویر ویژگی', type: 'image' },
];
function Dashboard({ me, onLogout }) {
  const { show, node: toastNode } = useToast();
  const [tab, setTab] = useState('content');
  const [data, setData] = useState(null);
  const canEdit = RANK[me.role] >= RANK.editor;
  const canAdmin = RANK[me.role] >= RANK.admin;

  const reload = async () => { const r = await apiJSON('/api/admin/data'); setData(r.data); };
  useEffect(() => { reload().catch(() => {}); }, []);

  const logout = async () => { try { await apiJSON('/api/admin/logout', 'POST', {}); } catch {} onLogout(); };

  const tabs = TABS.filter((t) => !t.adminOnly || canAdmin);

  return (
    <div className="admin-shell">
      <aside className="admin-side">
        <div className="admin-logo"><span className="brand-cube" /> هربی</div>
        <nav className="admin-nav">
          {tabs.map((t) => (
            <button key={t.key} className={tab === t.key ? 'active' : ''} onClick={() => setTab(t.key)}>{t.label}</button>
          ))}
        </nav>
        <div className="admin-side-foot">
          <span className="pill">{me.user} · {ROLE_LABELS[me.role] || me.role}</span>
          <a href="/" className="btn btn-ghost btn-sm" target="_blank" rel="noopener">مشاهدهٔ سایت ↗</a>
          <button className="btn btn-ghost btn-sm" onClick={logout}>خروج</button>
        </div>
      </aside>
      <main className="admin-main">
        <header className="admin-head">
          <h2>{tabs.find((t) => t.key === tab)?.label.replace(/^[^\s]+\s/, '') || ''}</h2>
          <ThemeToggle />
        </header>
        {toastNode}
        {!data && <p className="muted">در حال بارگذاری…</p>}
        {data && tab === 'content' && <ContentPanel data={data} canEdit={canEdit} reload={reload} toast={show} />}
        {data && tab === 'sections' && <SectionsPanel data={data} canEdit={canEdit} reload={reload} toast={show} />}
        {data && tab === 'roadmap' && <CollectionPanel title="رودمپ" hint="مراحل نقشهٔ راه و درصد پیشرفت (۰ تا ۱۰۰)." path="/api/admin/roadmap" fields={ROADMAP_FIELDS} blank={{ title: 'مرحلهٔ جدید', description: '', status: 'planned', progress: 0, sort: 99 }} data={data.roadmap} canEdit={canEdit} reload={reload} toast={show} />}
        {data && tab === 'plans' && <CollectionPanel title="پلن‌ها" hint="پلن‌های اشتراک؛ پلن‌های فعال روی لندینگ نمایش داده می‌شوند." path="/api/admin/plans" fields={PLAN_FIELDS} blank={{ name: 'پلن جدید', price: '۰', period: 'ماهانه', accent: 'blue', sort: 99, features: [], image: '', highlighted: false, active: true }} data={data.plans} canEdit={canEdit} reload={reload} toast={show} />}
        {data && tab === 'features' && <CollectionPanel title="ویژگی‌ها" hint="ویژگی‌های معرفی‌شده روی لندینگ. هر ویژگی یک صفحهٔ جزئیات دارد (/feature/:id)." path="/api/admin/features" fields={FEATURE_FIELDS} blank={{ title: 'ویژگی جدید', category: 'عمومی', icon: '✨', sort: 99, description: '', image: '' }} data={data.features} canEdit={canEdit} reload={reload} toast={show} />}
        {tab === 'visitors' && <VisitorsPanel />}
        {tab === 'leads' && <LeadsPanel />}
        {tab === 'users' && <UsersPanel canAdmin={canAdmin} reload={reload} toast={show} />}
        {tab === 'log' && <LogPanel />}
        {data && tab === 'settings' && <SettingsPanel data={data} canEdit={canEdit} canAdmin={canAdmin} reload={reload} toast={show} />}
      </main>
    </div>
  );
}

function ThemeToggle() {
  const [theme, setTheme] = useState(document.documentElement.getAttribute('data-theme') || 'dark');
  const toggle = () => {
    const next = theme === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    localStorage.setItem('herbie_theme', next);
    setTheme(next);
  };
  return (
    <button className="theme-toggle" onClick={toggle} aria-label="حالت روز/شب">
      <span className={`tt-sun`}>☀️</span><span className="tt-moon">🌙</span>
    </button>
  );
}

// ---------------------------------------------------------------- entry
export default function AdminApp() {
  const [me, setMe] = useState(null);
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    const saved = localStorage.getItem('herbie_theme');
    document.documentElement.setAttribute('data-theme', saved || 'dark');
    apiJSON('/api/admin/me').then((r) => setMe({ user: r.user, role: r.role })).catch(() => {}).finally(() => setChecking(false));
  }, []);

  if (checking) return <div className="login-screen"><p className="muted">…</p></div>;
  if (!me) return <Login onDone={setMe} />;
  return <Dashboard me={me} onLogout={() => setMe(null)} />;
}
