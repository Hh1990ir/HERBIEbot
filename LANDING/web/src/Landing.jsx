import { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { Routes, Route, Link, useParams } from 'react-router-dom';
import Herbie2D from './components/Herbie2D.jsx';
import { getJSON, faNum } from './lib/api.js';
import { useTheme } from './lib/useTheme.js';
import { useReveal, useTilt } from './lib/effects.js';
import { powerOn, blip, hover as sndHover, click as sndClick } from './lib/sound.js';
import { useSoundEnabled, setSoundEnabled, initSound } from './lib/useSound.js';

const Ctx = createContext(null);
const useData = () => useContext(Ctx);

// ---------------------------------------------------------------- layout bits
function Aurora() {
  return (
    <div className="aurora" aria-hidden="true">
      <span className="aurora-blob a1" /><span className="aurora-blob a2" /><span className="aurora-blob a3" />
    </div>
  );
}

function brandOf(content) {
  return { name: content?.brand || 'هربی', latin: content?.brand_latin || 'H.E.R.B.I.E' };
}

function Nav({ content, onTheater }) {
  const { theme, toggle } = useTheme();
  const [open, setOpen] = useState(false);
  const [scrolled, setScrolled] = useState(false);
  const soundOn = useSoundEnabled();
  useEffect(() => {
    const on = () => setScrolled(window.scrollY > 20);
    window.addEventListener('scroll', on, { passive: true }); on();
    return () => window.removeEventListener('scroll', on);
  }, []);
  const toggleSound = () => {
    const next = !soundOn;
    setSoundEnabled(next);
    if (next) powerOn(); else blip(false);
  };
  const sections = useData()?.sections || [];
  const links = sections.filter((s) => s.key !== 'hero');
  const { name, latin } = brandOf(content);
  return (
    <>
      <div className="scroll-progress" style={{ width: `${scrollPct()}%` }} id="scrollProgress" />
      <nav className={`nav${scrolled ? ' scrolled' : ''}`} id="nav">
        <div className="nav-inner">
          <a className="brand" href="#top"><span className="brand-cube" />{name} <b>{latin}</b></a>
          <div className={`nav-links${open ? ' open' : ''}`} id="navLinks">
            {links.map((s) => (
              <a key={s.key} href={`#sec-${s.key}`} onClick={() => setOpen(false)}>{s.title}</a>
            ))}
            <a className="btn btn-primary btn-sm" href="#sec-contact" onClick={() => setOpen(false)}>شروع کنید</a>
          </div>
          <div className="nav-actions">
            <button className="theme-toggle icon-btn" onClick={onTheater} aria-label="حالت نمایش تمام‌صفحه" title="حالت تئاتر">
              <span>🎬</span>
            </button>
            <button className="theme-toggle icon-btn" onClick={toggleSound} aria-label={soundOn ? 'قطع صدای ربات' : 'پخش صدای ربات'} title="صدای روشن‌شدن ربات">
              <span>{soundOn ? '🔊' : '🔇'}</span>
            </button>
            <button className="theme-toggle" onClick={toggle} aria-label="حالت روز/شب">
              <span className="tt-sun">☀️</span><span className="tt-moon">🌙</span>
            </button>
            <button className="nav-burger" onClick={() => setOpen((o) => !o)} aria-label="منو">☰</button>
          </div>
        </div>
      </nav>
    </>
  );
}

function scrollPct() {
  const h = document.documentElement.scrollHeight - window.innerHeight;
  return h > 0 ? (window.scrollY / h) * 100 : 0;
}

function Footer({ content }) {
  let links = [];
  try { links = JSON.parse(content?.footer_links || '[]'); } catch { links = []; }
  const { name, latin } = brandOf(content);
  return (
    <footer className="footer">
      <div className="footer-inner">
        <div className="footer-brand">
          <span className="brand-cube" />
          <div>
            <strong>{name}</strong> <b>{latin}</b>
            <p>{content?.footer_about || ''}</p>
          </div>
        </div>
        <div className="footer-links" id="footerLinks">
          {links.map((l, i) => <a key={i} href={l.href}>{l.label}</a>)}
        </div>
      </div>
      <div className="footer-bottom">
        <span>© {new Date().getFullYear()} {name} · {latin}</span>
        <span className="muted">ساخته‌شده با Node.js · React · Express</span>
      </div>
      <a className="admin-fab" href="/admin" title="پنل مدیریت">⚙️</a>
    </footer>
  );
}

// ---------------------------------------------------------------- section head
function Head({ title, sub }) {
  return (
    <div className="section-head reveal">
      <h2>{title}</h2>
      {sub && <p>{sub}</p>}
    </div>
  );
}

// ---------------------------------------------------------------- hero
function Hero({ data }) {
  const c = data.content;
  const drag = useRef(null);
  const [dragging, setDragging] = useState(false);
  const down = (e) => {
    drag.current = { x: e.clientX, y: e.clientY };
    setDragging(true);
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch {}
  };
  const move = (e) => {
    if (!drag.current) return;
    const dx = e.clientX - drag.current.x;
    const dy = e.clientY - drag.current.y;
    drag.current = { x: e.clientX, y: e.clientY };
    window.dispatchEvent(new CustomEvent('herbie:drag', { detail: { dx, dy } }));
  };
  const up = () => { drag.current = null; setDragging(false); };
  const reset = () => window.dispatchEvent(new CustomEvent('herbie:reset'));
  return (
    <section id="top" className="section hero" data-section="hero">
      <div className="hero-grid">
        <div className="hero-copy reveal">
          <span className="badge">{c.hero_badge}</span>
          <h1 className="hero-title">{c.hero_title}</h1>
          <p className="hero-sub">{c.hero_subtitle}</p>
          <div className="hero-cta">
            <a className="btn btn-primary" href="#sec-contact">{c.hero_cta_primary}</a>
            <a className="btn btn-ghost" href="#sec-roadmap">{c.hero_cta_secondary}</a>
          </div>
          <div className="hero-intro" role="note">
            <div className="hi-avatar"><Herbie2D /></div>
            <div className="hi-body">
              <strong>سلام! من هربی‌ام 👋</strong>
              <p>{c.hero_note || c.hero_badge}</p>
              <a className="btn btn-primary btn-sm" href="#sec-contact">شروع گفتگو</a>
            </div>
          </div>
        </div>
        <div
          className={`hero-stage reveal${dragging ? ' dragging' : ''}`}
          role="img"
          aria-label="شخصیت کارتونی هربی — با حرکت ماوس بچرخانید"
          title="با حرکت ماوس بچرخانید · دوبار کلیک = بازنشانی"
          onPointerDown={down}
          onPointerMove={move}
          onPointerUp={up}
          onPointerCancel={up}
          onDoubleClick={reset}
        >
          <Herbie2D />
          <div className="orbit-ring"><span /><span /><span /></div>
          <span className="stage-hint">🖱 حرکت ماوس = چرخش و نگاه هربی</span>
        </div>
      </div>
      <a className="scroll-hint" href="#sec-features" aria-label="اسکرول"><span /></a>
    </section>
  );
}

// ---------------------------------------------------------------- features
function Features({ data }) {
  const cats = useMemo(() => [...new Set((data.features || []).map((f) => f.category))], [data.features]);
  const [picked, setPicked] = useState(null);
  const active = picked || cats[0];
  const list = (data.features || []).filter((f) => f.category === active);
  useReveal([active]); useTilt([active]);
  return (
    <section id="sec-features" className="section" data-section="features">
      <Head title="قابلیت‌های هربی" sub="همهٔ آنچه برای مدیریت هوشمند یک گروه ایتا لازم دارید — یکجا و محلی." />
      <div className="feature-tabs" id="featureTabs">
        {cats.map((c) => (
          <button key={c} className={active === c ? 'active' : ''} onClick={() => setPicked(c)}>{c}</button>
        ))}
      </div>
      <div className="feature-grid" id="featureGrid">
        {list.map((f, i) => (
          <Link className="feature-card reveal" key={f.id} to={`/feature/${f.id}`} style={{ transitionDelay: `${(i % 6) * 50}ms` }}>
            <div className="ic">{f.icon || '✨'}</div>
            <h3>{f.title}</h3>
            <p>{f.description}</p>
          </Link>
        ))}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- roadmap
function Roadmap({ data }) {
  const labels = { done: 'انجام‌شده', in_progress: 'در حال انجام', planned: 'برنامه‌ریزی‌شده' };
  return (
    <section id="sec-roadmap" className="section" data-section="roadmap">
      <Head title="نقشهٔ راه" sub="مسیر واقعی توسعهٔ هربی — با درصد پیشرفت قابل‌ویرایش." />
      <div className="roadmap" id="roadmap">
        {(data.roadmap || []).map((r) => (
          <div className={`rm-item ${r.status} reveal`} key={r.id}>
            <div className="rm-top">
              <h3>{r.title}</h3>
              <span className={`rm-status ${r.status}`}>{labels[r.status] || r.status}</span>
            </div>
            <p>{r.description}</p>
            <div className="rm-bar"><i style={{ width: `${Number(r.progress) || 0}%` }} /></div>
            <div className="rm-pct">{faNum(r.progress)}٪ پیشرفت</div>
          </div>
        ))}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- plans
function Plans({ data }) {
  const accent = { blue: 'var(--brand)', cyan: 'var(--brand-2)', slate: 'var(--muted)', violet: 'var(--brand-3)' };
  return (
    <section id="sec-plans" className="section" data-section="plans">
      <Head title="پلن‌های اشتراک" sub="از رایگان تا سازمانی — هر پلن روی قابلیت‌های واقعی هربی بنا شده." />
      <div className="plan-grid" id="planGrid">
        {(data.plans || []).map((p, i) => (
          <div className={`plan-card reveal${p.highlighted ? ' highlighted' : ''}`} key={p.id} style={{ transitionDelay: `${i * 80}ms` }}>
            {p.highlighted ? <span className="plan-tag">پیشنهادی</span> : null}
            {p.image ? <img src={p.image} alt={p.name} style={{ borderRadius: 12, marginBottom: 10 }} /> : null}
            <h3>{p.name}</h3>
            <div className="plan-price" style={{ color: accent[p.accent] || 'var(--brand-2)' }}>{p.price}<small>{p.period}</small></div>
            <ul className="plan-features">{(p.features || []).map((f, j) => <li key={j}>{f}</li>)}</ul>
            <a className="btn btn-primary" href="#sec-contact">انتخاب پلن</a>
          </div>
        ))}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- contact
function Contact() {
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setStatus(null);
    const fd = Object.fromEntries(new FormData(e.target).entries());
    try {
      const res = await fetch('/api/contact', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      const json = await res.json();
      if (!json.ok) throw new Error(json.error || 'fail');
      setStatus({ ok: true, msg: 'درخواست شما ثبت شد. به‌زودی پاسخ می‌دهیم. ✅' });
      e.target.reset();
    } catch {
      setStatus({ ok: false, msg: 'ارسال نشد؛ لطفاً دوباره تلاش کنید.' });
    } finally { setBusy(false); }
  };
  return (
    <section id="sec-contact" className="section" data-section="contact">
      <div className="contact-card reveal">
        <div className="contact-copy">
          <h2>گفت‌وگو با هربی را شروع کنید</h2>
          <p>فرم را پر کنید تا برای راه‌اندازی و دموی اختصاصی با شما تماس بگیریم.</p>
          <ul className="contact-points">
            <li>⚡ راه‌اندازی روی لوکال‌هاست شما</li>
            <li>🔒 داده‌ها کاملاً روی سیستم خودتان</li>
            <li>🤖 موتور محلی Gemma 4</li>
          </ul>
        </div>
        <form className="contact-form" id="contactForm" onSubmit={submit}>
          <label>نام شما<input name="name" required /></label>
          <label>راه ارتباط (ایمیل/آیدی)<input name="contact" required /></label>
          <label>پیام<textarea name="message" rows="4" /></label>
          <button className="btn btn-primary" disabled={busy}>{busy ? 'در حال ارسال…' : 'ارسال درخواست'}</button>
          {status && <p className={`form-status ${status.ok ? 'ok' : 'err'}`}>{status.msg}</p>}
        </form>
      </div>
    </section>
  );
}

const SECTION_MAP = { hero: Hero, features: Features, roadmap: Roadmap, plans: Plans, contact: Contact };

function Home() {
  const data = useData();
  useReveal([data]); useTilt([data]);
  return (
    <>
      {(data.sections || []).map((s) => {
        const C = SECTION_MAP[s.key];
        return C ? <C key={s.key} data={data} /> : null;
      })}
    </>
  );
}

// ---------------------------------------------------------------- feature detail
function FeatureDetail() {
  const { id } = useParams();
  const data = useData();
  const [feature, setFeature] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => {
    setFeature(null); setErr(null);
    getJSON(`/api/public/feature/${id}`).then(setFeature).catch((e) => setErr(e.message));
    window.scrollTo(0, 0);
  }, [id]);
  const related = (data.features || []).filter((f) => String(f.id) !== String(id)).slice(0, 3);
  return (
    <section className="section detail" style={{ paddingTop: 120 }}>
      <p style={{ marginBottom: 18 }}><Link to="/" className="btn btn-ghost btn-sm">← بازگشت به خانه</Link></p>
      {err && <p className="form-status err">یافت نشد ({err})</p>}
      {feature && (
        <div className="detail-card reveal in">
          <div className="detail-head">
            <div className="detail-ic">{feature.icon || '✨'}</div>
            <div>
              <span className="badge">{feature.category}</span>
              <h1 className="detail-title">{feature.title}</h1>
            </div>
          </div>
          {feature.image && <img className="detail-img" src={feature.image} alt={feature.title} />}
          <p className="detail-desc">{feature.description}</p>
          <div className="detail-actions">
            <Link to="/#sec-plans" className="btn btn-primary">مشاهدهٔ پلن‌ها</Link>
            <Link to="/#sec-contact" className="btn btn-ghost">درخواست دمو</Link>
          </div>
        </div>
      )}
      {related.length > 0 && (
        <div style={{ marginTop: 40 }}>
          <h2 className="section-head" style={{ fontSize: 24 }}>ویژگی‌های مرتبط</h2>
          <div className="feature-grid">
            {related.map((f) => (
              <Link className="feature-card reveal in" key={f.id} to={`/feature/${f.id}`}>
                <div className="ic">{f.icon || '✨'}</div>
                <h3>{f.title}</h3>
                <p>{f.description.length > 90 ? f.description.slice(0, 90) + '…' : f.description}</p>
              </Link>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- theater
function Theater({ open, onClose }) {
  const drag = useRef(null);
  useEffect(() => {
    if (!open) return;
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);
  if (!open) return null;
  const down = (e) => {
    drag.current = { x: e.clientX, y: e.clientY };
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch {}
  };
  const move = (e) => {
    if (!drag.current) return;
    const dx = e.clientX - drag.current.x;
    const dy = e.clientY - drag.current.y;
    drag.current = { x: e.clientX, y: e.clientY };
    window.dispatchEvent(new CustomEvent('herbie:drag', { detail: { dx, dy } }));
  };
  const up = () => { drag.current = null; };
  const reset = () => window.dispatchEvent(new CustomEvent('herbie:reset'));
  return (
    <>
      <div
        className="theater-backdrop"
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={up}
        onPointerCancel={up}
        onDoubleClick={reset}
        aria-hidden="true"
      />
      <div className="theater-ui">
        <div className="theater-stage"><Herbie2D theater /></div>
        <div className="theater-top">
          <span className="theater-title"><span className="brand-cube" /> H.E.R.B.I.E</span>
          <div className="theater-actions">
            <button className="btn btn-ghost btn-sm" onClick={reset}>↺ بازنشانی زاویه</button>
            <button className="btn btn-primary btn-sm" onClick={onClose}>✕ بستن (Esc)</button>
          </div>
        </div>
        <p className="theater-hint">🖱 حرکت ماوس = چرخش و نگاه · دوبار کلیک = بازنشانی · Esc = بستن</p>
      </div>
    </>
  );
}

// ---------------------------------------------------------------- app shell
export default function App() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [theater, setTheater] = useState(false);

  useEffect(() => {
    getJSON('/api/public/content').then(setData).catch((e) => setError(e.message));
    // privacy-friendly visit tracking
    let vid = localStorage.getItem('herbie_vid');
    if (!vid) { vid = Math.random().toString(36).slice(2) + Date.now().toString(36); localStorage.setItem('herbie_vid', vid); }
    fetch('/api/track', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ visitorId: vid, path: location.pathname, referrer: document.referrer || '' }),
      keepalive: true,
    }).catch(() => {});
  }, []);

  // sound + global UI hover/click sounds
  useEffect(() => {
    initSound();
    const hoverSel = 'a, button, .feature-card, .plan-card, .rm-item';
    const onOver = (e) => {
      const el = e.target.closest && e.target.closest(hoverSel);
      if (!el) return;
      if (e.relatedTarget && el.contains(e.relatedTarget)) return;
      sndHover();
    };
    const onClick = (e) => {
      if (e.target.closest && e.target.closest('a, button')) sndClick();
    };
    document.addEventListener('mouseover', onOver);
    document.addEventListener('click', onClick, true);
    return () => {
      document.removeEventListener('mouseover', onOver);
      document.removeEventListener('click', onClick, true);
    };
  }, []);

  // theater mode: lock page scroll (the 2D character renders in the overlay)
  useEffect(() => {
    document.documentElement.classList.toggle('theater-on', theater);
  }, [theater]);

  useEffect(() => {
    if (!data) return;
    const c = data.content || {};
    if (c.meta_title) document.title = c.meta_title;
    const md = document.querySelector('meta[name="description"]');
    if (md && c.meta_description) md.setAttribute('content', c.meta_description);
    if (c.theme_color) {
      document.querySelector('meta[name="theme-color"]')?.setAttribute('content', c.theme_color);
      document.documentElement.style.setProperty('--brand', c.theme_color);
    }
  }, [data]);

  if (error) return <main className="section" style={{ paddingTop: 120 }}><p className="form-status err">خطا در بارگذاری محتوا: {error}</p></main>;
  if (!data) return <main className="section" style={{ paddingTop: 120 }}><p className="muted">در حال بارگذاری…</p></main>;

  return (
    <Ctx.Provider value={data}>
      <Aurora />
      <Nav content={data.content} onTheater={() => setTheater(true)} />
      <main>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/feature/:id" element={<FeatureDetail />} />
          <Route path="*" element={<Home />} />
        </Routes>
      </main>
      <Footer content={data.content} />
      <Theater open={theater} onClose={() => setTheater(false)} />
    </Ctx.Provider>
  );
}
