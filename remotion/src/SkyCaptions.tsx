import React from 'react';
import {AbsoluteFill, staticFile, useCurrentFrame, useVideoConfig, spring, delayRender, continueRender} from 'remotion';

// Skywalker caption overlay: riyio's 15 typography styles (riyio-edits 0d8ba75 JuraijEdit.tsx, copied as-is).
// Rendered on a transparent 1080x1920 frame and laid over the finished Short by pipeline.py.
// Captions: speaker-side styles adapted from pro-edit (caption_patterns.py P01-P15 + vicestyle.py). R00 glow is retired (never picked).

type CapWord = {t: string; c: string; size: number; s: number; e?: number; small?: boolean;
  g?: string; f?: string; wt?: number; italic?: boolean; key?: boolean; dim?: boolean};
type CapLine = {h: number; sp: number; words: CapWord[]};
type CapEvent = {start: number; end: number; x: number; y: number; w: number; h: number; pad: number;
  align: 'left' | 'right' | 'center'; zone: string; punch: boolean; ls?: number; lines: CapLine[];
  look?: string; style?: string; fx?: string; reveal?: string};

// Bundled OFL fonts (remotion/public/fonts) so the runner always has them.
const FONT_FACES: [string, string, FontFaceDescriptors][] = [
  ['RiyioAnton', 'fonts/Anton-Regular.ttf', {weight: '400'}],
  ['RiyioArchivo', 'fonts/ArchivoBlack-Regular.ttf', {weight: '400'}],
  ['RiyioBebas', 'fonts/BebasNeue-Regular.ttf', {weight: '400'}],
  ['RiyioFredoka', 'fonts/Fredoka-VF.ttf', {weight: '300 700'}],
  ['RiyioCaveat', 'fonts/CaveatBrush-Regular.ttf', {weight: '400'}],
  ['RiyioCourier', 'fonts/CourierPrime-Bold.ttf', {weight: '400'}],
  ['RiyioMontserrat', 'fonts/Montserrat-VF.ttf', {weight: '100 900'}],
  ['RiyioPoppins', 'fonts/Poppins-Black.ttf', {weight: '400'}],
  ['RiyioBarlow', 'fonts/BarlowCondensed-BlackItalic.ttf', {weight: '400'}],
  ['RiyioRaleway', 'fonts/Raleway-VF.ttf', {weight: '100 900'}],
  ['RiyioOswald', 'fonts/Oswald-VF.ttf', {weight: '200 700'}],
  ['RiyioRubik', 'fonts/Rubik-VF.ttf', {weight: '300 900'}],
  ['RiyioRubikDirt', 'fonts/RubikDirt-Regular.ttf', {weight: '400'}],
  ['RiyioBangers', 'fonts/Bangers-Regular.ttf', {weight: '400'}],
  ['RiyioTiltNeon', 'fonts/TiltNeon-VF.ttf', {weight: '400'}],
  ['RiyioInter', 'fonts/Inter-VF.ttf', {weight: '100 900'}],
  // reference caption fonts (ref_caption_styles.py, BiBi Dec 8)
  ['RefOrbitron', 'fonts/Orbitron-VF.ttf', {weight: '400 900'}],
  ['RefAudiowide', 'fonts/Audiowide-Regular.ttf', {weight: '400'}],
  ['RefExo2Italic', 'fonts/Exo2-Italic-VF.ttf', {weight: '100 900', style: 'italic'}],
  ['RefRajdhani', 'fonts/Rajdhani-Bold.ttf', {weight: '400'}],
  ['RefRusso', 'fonts/RussoOne-Regular.ttf', {weight: '400'}],
];
if (typeof document !== 'undefined') {
  const handle = delayRender('riyio-fonts');
  Promise.all(FONT_FACES.map(([fam, file, desc]) => new FontFace(fam, `url('${staticFile(file)}')`, desc).load()))
    .then((faces) => { faces.forEach((f) => (document.fonts as unknown as {add: (x: FontFace) => void}).add(f)); continueRender(handle); })
    .catch((e) => { console.error('font load failed', e); continueRender(handle); });
}
const FONT: Record<string, string> = {anton: '"RiyioAnton", "Anton", Impact, sans-serif', archivo: '"RiyioArchivo", sans-serif', bebas: '"RiyioBebas", sans-serif', fredoka: '"RiyioFredoka", sans-serif',
  caveat: '"RiyioCaveat", cursive', courier: '"RiyioCourier", monospace', montserrat: '"RiyioMontserrat", sans-serif',
  poppins: '"RiyioPoppins", sans-serif', barlow: '"RiyioBarlow", sans-serif', raleway: '"RiyioRaleway", sans-serif',
  oswald: '"RiyioOswald", sans-serif', rubik: '"RiyioRubik", sans-serif', rubikdirt: '"RiyioRubikDirt", sans-serif',
  bangers: '"RiyioBangers", cursive', tiltneon: '"RiyioTiltNeon", sans-serif', inter: '"RiyioInter", sans-serif',
  orbitron: '"RefOrbitron", sans-serif', audiowide: '"RefAudiowide", sans-serif', exo2i: '"RefExo2Italic", sans-serif',
  rajdhani: '"RefRajdhani", sans-serif', russo: '"RefRusso", sans-serif'};
// CSS weight per font (must match FONT_AXES in pipeline_lib/captions.py, which measures the same text)
const WEIGHT: Record<string, number> = {fredoka: 700, montserrat: 800, raleway: 300, oswald: 700, rubik: 800, inter: 600};

// The 15 letter treatments (BiBi Dec 4: real different styles, not colour swaps). Per word: c = palette colour,
// active = the word being said now, spoken = already said.
const lookStyle = (look: string, w: CapWord, active: boolean, spoken: boolean, wi: number): React.CSSProperties => {
  const z = w.size;
  const c = w.small ? '#FFFFFF' : w.c;
  switch (look) {
    case 'outline':      // heavy wide sans, thick hard black outline, no shadow
      return {color: c, WebkitTextStroke: `${Math.round(z / 8)}px #000`, paintOrder: 'stroke fill'};
    case 'condensed':    // tall condensed caps, tracked out, soft cinematic shadow, no outline
      return {color: w.small ? '#EDEDED' : c, WebkitTextStroke: `${Math.max(2, Math.round(z / 16))}px #000`, paintOrder: 'stroke fill'};
    case 'rounded':      // soft rounded lowercase, white letters in a fat coloured outline
      return {color: '#FFFFFF', WebkitTextStroke: `${Math.round(z / 6)}px ${w.small ? '#EC4899' : w.c}`, paintOrder: 'stroke fill',
        textShadow: '0 5px 0 rgba(0,0,0,0.55)'};
    case 'hand':         // marker handwriting, slight tilt per word
      return {color: c, transform: `rotate(${wi % 2 ? 3 : -4}deg)`, display: 'inline-block', WebkitTextStroke: `${Math.max(2, Math.round(z / 16))}px #000`, paintOrder: 'stroke fill'};
    case 'typewriter':   // monospace cream letters typed one by one
      return {color: '#F5ECD7', WebkitTextStroke: `${Math.max(2, Math.round(z / 16))}px #000`, paintOrder: 'stroke fill'};
    case 'pill':         // every word on its own rounded pill, key words on a coloured pill
      return {color: w.small ? '#111' : '#FFF', background: w.small ? '#FFFFFF' : w.c, borderRadius: z, padding: `${Math.round(z * 0.12)}px ${Math.round(z * 0.28)}px`,
        boxShadow: '0 4px 12px rgba(0,0,0,0.5)'};
    case 'karaoke':      // whole line visible, the spoken word lights up and grows, the rest stay dim
      return {color: active ? c : spoken ? '#FFFFFF' : 'rgba(255,255,255,0.38)', WebkitTextStroke: `${Math.round(z / 14)}px #000`,
        paintOrder: 'stroke fill', transform: active ? 'scale(1.12)' : 'none', display: 'inline-block',
        margin: active ? `0 ${Math.round(z * 0.07)}px` : 0};
    case 'italic':       // condensed black italic with a long double drop shadow
      return {color: c, textShadow: '4px 4px 0 #000, 10px 10px 0 rgba(220,38,38,0.9)'};
    case 'thin':         // light-weight wide-tracked lowercase
      return {color: c, WebkitTextStroke: `${Math.max(2, Math.round(z / 18))}px #000`, paintOrder: 'stroke fill'};
    case 'stack':        // tiny stacked words + one giant key word
      return w.small ? {color: '#FFFFFF', fontWeight: 400, textShadow: '0 2px 6px rgba(0,0,0,0.95)'}
        : {color: c, textShadow: '0 6px 0 rgba(0,0,0,0.85)', letterSpacing: '-0.01em'};
    case 'marker':       // highlighter band behind key words
      return w.small ? {color: '#FFFFFF', textShadow: '0 3px 8px rgba(0,0,0,0.95)'}
        : {color: '#111', background: `linear-gradient(180deg, transparent 32%, ${w.c} 32%, ${w.c} 92%, transparent 92%)`, padding: `0 ${Math.round(z * 0.1)}px`};
    case 'stamp':        // rough ink stamp letters (block gets a rough frame + tilt)
      return {color: '#EF4444', textShadow: '0 0 1px rgba(0,0,0,0.6)'};
    case 'comic':        // comic caps, black outline, hard offset shadow, bouncing tilt
      return {color: w.small ? '#111111' : c, transform: `rotate(${wi % 2 ? 4 : -4}deg)`, display: 'inline-block'};
    case 'neon':         // neon tube sans: white core, coloured glow
      {const g = w.small ? '#EC4899' : c;
       return {color: '#FFFFFF', textShadow: `0 0 4px #fff, 0 0 10px ${g}, 0 0 22px ${g}, 0 0 44px ${g}`};}
    case 'bar':          // plain subtitle text, dark bar behind the whole block
      return {color: c};
    default:             // old Anton + hard shadow (only for old plans)
      return {color: w.c, WebkitTextStroke: `${Math.max(2, Math.round(z / 28))}px #000`, paintOrder: 'stroke fill',
        textShadow: `${Math.max(3, Math.round(z / 16))}px ${Math.max(3, Math.round(z / 16))}px 0 rgba(0,0,0,0.92)`};
  }
};
const blockStyle = (look: string): React.CSSProperties => {
  if (look === 'bar') return {background: 'rgba(0,0,0,0.72)', borderRadius: 10};
  if (look === 'comic') return {background: '#FFFFFF', border: '6px solid #111', borderRadius: '46%', boxShadow: '8px 8px 0 #111'};
  if (look === 'stamp') return {border: '6px solid rgba(239,68,68,0.9)', borderRadius: 6, outline: '2px solid rgba(239,68,68,0.5)', outlineOffset: 4};
  return {};
};
const blockTilt = (look: string) => (look === 'stamp' ? ' rotate(-5deg)' : look === 'hand' ? ' rotate(-2deg)' : '');

const Caption: React.FC<{ev: CapEvent; t: number; frame: number; fps: number; font: string; fontKey: string; look: string}> = ({ev, t, frame, fps, font, fontKey, look}) => {
  const f0 = Math.round(ev.start * fps);
  const glow = false;   // R00 / Playfair glow is retired in Skywalker: never drawn
  // pro-edit pop 80% -> 100% (shadow looks); reference glow pops 1.2 -> 1.0
  const pop = spring({frame: frame - f0, fps, config: {damping: 13, stiffness: 280}, durationInFrames: glow ? 6 : 5});
  const scale = glow ? 1.2 - 0.2 * pop : 0.8 + 0.2 * pop;
  const shake = ev.punch ? `translate(${Math.sin(frame * 2.3) * 5}px, ${Math.cos(frame * 3.1) * 4}px)` : '';
  const origin = ev.align === 'left' ? 'left center' : ev.align === 'right' ? 'right center' : 'center';
  return (
    <div style={{position: 'absolute', left: ev.x, top: ev.y, width: ev.w, height: ev.h, padding: ev.pad, boxSizing: 'border-box',
      transform: `scale(${scale}) ${shake}${blockTilt(look)}`, transformOrigin: origin, zIndex: 25, ...blockStyle(look),
      display: 'flex', flexDirection: 'column', gap: 6, justifyContent: 'center'}}>
      {ev.lines.map((ln, li) => (
        <div key={li} style={{display: 'flex', alignItems: 'baseline', gap: ln.sp, height: ln.h,
          justifyContent: ev.align === 'left' ? 'flex-start' : ev.align === 'right' ? 'flex-end' : 'center'}}>
          {ln.words.map((w, wi) => {
            const spoken = t >= w.s - 0.04; // word-level reveal = lip sync
            const nxt = ln.words[wi + 1] || (ev.lines[li + 1] || {words: []}).words[0];
            const active = spoken && (nxt ? t < nxt.s - 0.04 : true);
            const style: React.CSSProperties = glow
              ? {color: w.c, textShadow: `0 0 15px ${w.c}, 0 0 5px ${w.c}, 0 4px 10px rgba(0,0,0,0.95)`, fontWeight: 800}
              : lookStyle(look, w, active, spoken, wi + li * 3);
            // karaoke shows the whole line from the start (dim), every other look reveals word by word
            const visible = look === 'karaoke' ? true : spoken;
            let txt = w.t;
            if (look === 'typewriter' && spoken && w.e && w.e > w.s) {   // typed letter by letter while it is said
              const k = Math.ceil(txt.length * Math.min(1, Math.max(0.15, (t - w.s) / Math.max(0.12, w.e - w.s))));
              txt = txt.slice(0, k) + (active ? '\u258C' : '');
            }
            return (
              <span key={wi} style={{fontFamily: font, fontWeight: WEIGHT[fontKey] || 400, fontSize: w.size, lineHeight: 1,
                whiteSpace: 'nowrap', letterSpacing: `${ev.ls || 0}em`, ...style, opacity: visible ? 1 : 0}}>{txt}</span>
            );
          })}
        </div>
      ))}
    </div>
  );
};


// Reference captions (ref_caption_styles.py G01-G15, BiBi Dec 8 2026): the style changes every line; each word fades
// in on its spoken start (digital looks type the letters in), key word in its accent colour, soft glow in the
// style's colour, scanline / RGB-glitch treatments, the phrase fades out. Nothing behind the words.
const clamp01 = (x: number) => Math.max(0, Math.min(1, x));
const RefCaption: React.FC<{ev: CapEvent; t: number; frame: number; fps: number}> = ({ev, t, frame, fps}) => {
  const f0 = Math.round(ev.start * fps);
  const enter = spring({frame: frame - f0, fps, config: {damping: 16, stiffness: 240}, durationInFrames: 6});
  const out = clamp01((ev.end - t) / 0.16);
  return (
    <div style={{position: 'absolute', left: ev.x, top: ev.y, width: ev.w, height: ev.h, padding: ev.pad, boxSizing: 'border-box',
      transform: `scale(${1.06 - 0.06 * enter})`, transformOrigin: 'center', zIndex: 25, opacity: out,
      display: 'flex', flexDirection: 'column', gap: 8, justifyContent: 'center'}}>
      {ev.lines.map((ln, li) => (
        <div key={li} style={{display: 'flex', alignItems: 'baseline', gap: ln.sp, height: ln.h, justifyContent: 'center'}}>
          {ln.words.map((w, wi) => {
            const g = w.g || w.c;
            const a = clamp01((t - (w.s - 0.05)) / 0.12);
            let shown = w.t;
            let hidden = '';
            if (ev.reveal === 'letters' && w.e && w.e > w.s) {
              const k = Math.ceil(w.t.length * clamp01((t - (w.s - 0.05)) / Math.max(0.12, (w.e - w.s) * 0.8)));
              shown = w.t.slice(0, k);
              hidden = w.t.slice(k);
            }
            const glow = `0 0 3px ${g}, 0 0 10px ${g}cc, 0 0 22px ${g}99, 0 0 40px ${g}55, 0 3px 8px rgba(0,0,0,0.55)`;
            const base: React.CSSProperties = {fontFamily: FONT[w.f || 'montserrat'] || FONT.montserrat, fontWeight: w.wt || 700,
              fontSize: w.size, lineHeight: 1.05, whiteSpace: 'nowrap', display: 'inline-block', color: w.c, textShadow: glow,
              opacity: a * (w.dim ? 0.5 : 1)};
            if (w.italic && w.f !== 'exo2i') base.transform = 'skewX(-11deg)';
            if (w.f === 'exo2i') base.fontStyle = 'italic';
            if (ev.fx === 'scan') {
              Object.assign(base, {color: 'transparent', textShadow: 'none',
                backgroundImage: `repeating-linear-gradient(180deg, ${w.c} 0px, ${w.c} 3px, rgba(0,0,0,0) 3px, rgba(0,0,0,0) 5px)`,
                WebkitBackgroundClip: 'text', backgroundClip: 'text',
                filter: `drop-shadow(0 0 5px ${g}) drop-shadow(0 0 14px ${g}aa)`});
            }
            if (ev.fx === 'glitch' && w.key) {
              const j = t - w.s < 0.35 ? ((frame % 4) - 1.5) * 3 : 0;
              base.textShadow = `-4px 0 rgba(255,0,60,0.9), 4px 0 rgba(0,235,255,0.75), 0 0 16px ${g}, 0 0 34px ${g}88`;
              base.transform = `${base.transform || ''} translateX(${j}px)`;
            }
            return (
              <span key={wi} style={base}>{shown}<span style={{opacity: 0}}>{hidden}</span></span>
            );
          })}
        </div>
      ))}
    </div>
  );
};

export type SkyCaptionsProps = {captions: CapEvent[]; captionFont: string; captionLook: string; durationInFrames: number};

export const SkyCaptions: React.FC<SkyCaptionsProps> = (p) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const font = FONT[p.captionFont] || FONT.anton;
  const t = frame / fps;   // caption times are on the output timeline
  const cap = (p.captions || []).find((c) => t >= c.start && t < c.end);
  return (
    <AbsoluteFill style={{backgroundColor: 'transparent'}}>
      {cap ? (cap.look === 'ref' ? <RefCaption ev={cap} t={t} frame={frame} fps={fps} />
        : <Caption ev={cap} t={t} frame={frame} fps={fps} font={font} fontKey={p.captionFont} look={p.captionLook} />) : null}
    </AbsoluteFill>
  );
};
