import { useEffect, useRef } from 'react';

// ============================================================================
// H.E.R.B.I.E — 2D cartoon character (pure SVG, vector, tiny & light).
// No WebGL. Motion is CSS; the "3D" feel is a pointer-driven perspective tilt.
// ============================================================================

export default function Herbie2D({ theater = false, className = '' }) {
  const wrapRef = useRef(null);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    let dragLean = 0;

    const onMove = (e) => {
      const nx = (e.clientX / window.innerWidth) * 2 - 1;   // -1 .. 1
      const ny = (e.clientY / window.innerHeight) * 2 - 1;
      el.style.setProperty('--ry', (nx * 11 + dragLean).toFixed(2) + 'deg');
      el.style.setProperty('--rx', (ny * -7).toFixed(2) + 'deg');
      el.style.setProperty('--ex', (nx * 6).toFixed(2) + 'px');   // eye shift
      el.style.setProperty('--ey', (ny * 5).toFixed(2) + 'px');
    };

    const onDrag = (e) => {
      const dx = (e.detail && e.detail.dx) || 0;
      dragLean = Math.max(-26, Math.min(26, dragLean + dx * 0.35));
      el.style.setProperty('--ry', dragLean.toFixed(2) + 'deg');
    };
    const onReset = () => { dragLean = 0; el.style.setProperty('--ry', '0deg'); };

    window.addEventListener('pointermove', onMove, { passive: true });
    window.addEventListener('herbie:drag', onDrag);
    window.addEventListener('herbie:reset', onReset);
    return () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('herbie:drag', onDrag);
      window.removeEventListener('herbie:reset', onReset);
    };
  }, []);

  return (
    <div className={`hb-wrap${theater ? ' hb-theater' : ''}${className ? ' ' + className : ''}`} ref={wrapRef} aria-hidden="true">
      <span className="hb-glow" />
      <div className="hb-tilt">
        <svg className="hb-svg" viewBox="0 0 400 560" xmlns="http://www.w3.org/2000/svg" role="img">
          <defs>
            <linearGradient id="hbWhite" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor="#ffffff" />
              <stop offset="0.55" stopColor="#eef3fc" />
              <stop offset="1" stopColor="#cfdaee" />
            </linearGradient>
            <linearGradient id="hbBlue" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor="#4a90ff" />
              <stop offset="1" stopColor="#1250c8" />
            </linearGradient>
            <linearGradient id="hbFace" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor="#1b2436" />
              <stop offset="1" stopColor="#0a1020" />
            </linearGradient>
            <linearGradient id="hbSilver" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0" stopColor="#eef3fb" />
              <stop offset="1" stopColor="#a6b1c6" />
            </linearGradient>
            <radialGradient id="hbLens" cx="0.4" cy="0.35" r="0.75">
              <stop offset="0" stopColor="#a9d6ff" />
              <stop offset="0.5" stopColor="#1f6bff" />
              <stop offset="1" stopColor="#0a2a66" />
            </radialGradient>
            <radialGradient id="hbGlow" cx="0.5" cy="0.5" r="0.5">
              <stop offset="0" stopColor="#bfe4ff" stopOpacity="0.95" />
              <stop offset="1" stopColor="#bfe4ff" stopOpacity="0" />
            </radialGradient>
            <radialGradient id="hbShadow" cx="0.5" cy="0.5" r="0.5">
              <stop offset="0" stopColor="#1e6bff" stopOpacity="0.45" />
              <stop offset="1" stopColor="#1e6bff" stopOpacity="0" />
            </radialGradient>
            <filter id="hbBlur" x="-40%" y="-40%" width="180%" height="180%">
              <feGaussianBlur stdDeviation="7" />
            </filter>
          </defs>

          {/* ground glow + shadow */}
          <ellipse cx="200" cy="512" rx="150" ry="40" fill="url(#hbShadow)" />
          <ellipse className="hb-shadow" cx="200" cy="506" rx="104" ry="20" fill="#1e6bff" opacity="0.28" filter="url(#hbBlur)" />

          <g className="hb-float">
            {/* ===================== skirt / hover base ===================== */}
            <g className="hb-skirt">
              <path d="M128 392 L272 392 L298 462 Q200 502 102 462 Z" fill="url(#hbBlue)" />
              <path d="M128 392 L272 392 L279 414 Q200 442 121 414 Z" fill="#ffffff" opacity="0.22" />
              <ellipse cx="200" cy="466" rx="98" ry="18" fill="#7cc4ff" opacity="0.55" filter="url(#hbBlur)" />
            </g>

            {/* ===================== waist ===================== */}
            <rect x="122" y="368" width="156" height="28" rx="14" fill="#dbe4f4" />
            <rect x="122" y="378" width="156" height="7" fill="url(#hbBlue)" opacity="0.9" />

            {/* ===================== torso ===================== */}
            <rect x="120" y="248" width="160" height="130" rx="34" fill="url(#hbWhite)" />
            <rect x="124" y="262" width="16" height="102" rx="8" fill="url(#hbBlue)" />
            <rect x="260" y="262" width="16" height="102" rx="8" fill="url(#hbBlue)" />
            <ellipse cx="176" cy="276" rx="42" ry="20" fill="#ffffff" opacity="0.55" />

            {/* chest panel + buttons */}
            <rect x="150" y="296" width="100" height="46" rx="13" fill="url(#hbFace)" />
            <circle cx="168" cy="312" r="5.4" fill="#8fd0ff" className="hb-led" />
            <circle cx="186" cy="312" r="5.4" fill="#5b6b86" />
            <circle cx="204" cy="312" r="5.4" fill="#5b6b86" />
            <circle cx="222" cy="312" r="5.4" fill="#5b6b86" />
            <circle cx="177" cy="328" r="4.6" fill="#5b6b86" />
            <circle cx="200" cy="328" r="4.6" fill="#5b6b86" />
            <circle cx="223" cy="328" r="4.6" fill="#5b6b86" />

            {/* the "4" badge */}
            <circle cx="200" cy="270" r="27" fill="none" stroke="#2f7bff" strokeWidth="5" />
            <text x="200" y="281" textAnchor="middle" fontFamily="Vazirmatn, Arial, sans-serif" fontWeight="800" fontSize="30" fill="#2f7bff">4</text>

            {/* H.E.R.B.I.E label */}
            <text x="200" y="362" textAnchor="middle" fontFamily="Vazirmatn, Arial, sans-serif" fontWeight="800" fontSize="12.5" letterSpacing="1.5" fill="#6f86b3">H.E.R.B.I.E</text>

            {/* ===================== neck ===================== */}
            <rect x="182" y="228" width="36" height="26" rx="9" fill="#b9c3d6" />

            {/* ===================== head ===================== */}
            <g className="hb-head">
              <rect x="104" y="126" width="192" height="112" rx="32" fill="url(#hbWhite)" />
              <rect x="100" y="110" width="200" height="46" rx="24" fill="url(#hbBlue)" />
              <rect x="128" y="112" width="120" height="14" rx="7" fill="#ffffff" opacity="0.25" />
              <rect x="126" y="150" width="148" height="78" rx="19" fill="url(#hbFace)" />

              {/* eyes */}
              <g className="hb-eyes">
                {/* left eye — camera lens */}
                <circle cx="166" cy="182" r="27" fill="url(#hbSilver)" />
                <circle className="hb-eye" cx="166" cy="182" r="21" fill="url(#hbLens)" />
                <circle className="hb-eye" cx="166" cy="182" r="12.5" fill="none" stroke="#0a2a66" strokeWidth="2" opacity="0.5" />
                <circle className="hb-eye" cx="166" cy="182" r="21" fill="url(#hbGlow)" />
                <circle className="hb-eye" cx="159" cy="174" r="5" fill="#ffffff" opacity="0.9" />
                {/* right eye — projector */}
                <circle cx="234" cy="182" r="27" fill="url(#hbSilver)" />
                <circle className="hb-eye" cx="234" cy="182" r="20" fill="#dff0ff" />
                <circle className="hb-eye" cx="234" cy="182" r="20" fill="url(#hbGlow)" />
                <circle className="hb-eye" cx="227" cy="174" r="4.4" fill="#ffffff" opacity="0.95" />
              </g>

              {/* mouth */}
              <path d="M 191 209 q 9 6 18 0" fill="none" stroke="#7aa0d8" strokeWidth="4" strokeLinecap="round" />

              {/* button row under eyes */}
              <circle cx="166" cy="220" r="3.6" fill="#5b6b86" />
              <circle cx="183" cy="220" r="3.6" fill="#5b6b86" />
              <circle cx="200" cy="220" r="3.6" fill="#8fd0ff" className="hb-led" />
              <circle cx="217" cy="220" r="3.6" fill="#5b6b86" />
              <circle cx="234" cy="220" r="3.6" fill="#5b6b86" />

              {/* ears */}
              <rect x="88" y="160" width="22" height="42" rx="11" fill="#9aa6bb" />
              <rect x="290" y="160" width="22" height="42" rx="11" fill="#9aa6bb" />

              {/* antenna */}
              <g className="hb-antenna">
                <rect x="226" y="82" width="5" height="34" rx="2.5" fill="#9aa6bb" />
                <circle cx="228.5" cy="78" r="9" fill="#7cc4ff" className="hb-led" />
                <circle cx="228.5" cy="78" r="15" fill="url(#hbGlow)" />
              </g>
            </g>

            {/* ===================== arms ===================== */}
            <g className="hb-arm hb-arm-l">
              <circle cx="112" cy="284" r="21" fill="url(#hbSilver)" />
              <rect x="92" y="292" width="26" height="66" rx="13" fill="url(#hbSilver)" transform="rotate(14 105 325)" />
              <circle cx="88" cy="356" r="15" fill="#9aa6bb" />
              <rect x="70" y="362" width="24" height="58" rx="12" fill="url(#hbSilver)" transform="rotate(8 82 391)" />
              <circle cx="74" cy="422" r="15" fill="url(#hbSilver)" />
              <g fill="#8b97ad">
                <rect x="52" y="430" width="8" height="26" rx="4" transform="rotate(-18 56 443)" />
                <rect x="66" y="434" width="8" height="28" rx="4" />
                <rect x="80" y="430" width="8" height="26" rx="4" transform="rotate(18 84 443)" />
              </g>
            </g>
            <g transform="translate(400 0) scale(-1 1)">
              <g className="hb-arm hb-arm-r">
                <circle cx="112" cy="284" r="21" fill="url(#hbSilver)" />
                <rect x="92" y="292" width="26" height="66" rx="13" fill="url(#hbSilver)" transform="rotate(14 105 325)" />
                <circle cx="88" cy="356" r="15" fill="#9aa6bb" />
                <rect x="70" y="362" width="24" height="58" rx="12" fill="url(#hbSilver)" transform="rotate(8 82 391)" />
                <circle cx="74" cy="422" r="15" fill="url(#hbSilver)" />
                <g fill="#8b97ad">
                  <rect x="52" y="430" width="8" height="26" rx="4" transform="rotate(-18 56 443)" />
                  <rect x="66" y="434" width="8" height="28" rx="4" />
                  <rect x="80" y="430" width="8" height="26" rx="4" transform="rotate(18 84 443)" />
                </g>
              </g>
            </g>
          </g>
        </svg>
      </div>
    </div>
  );
}
