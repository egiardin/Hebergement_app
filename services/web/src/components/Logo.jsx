/** Wordmark Pierre (mascotte + lettrage), conforme à docs/DESIGN_TOKENS.css. */
export default function Logo({ size = 28, tagline = null }) {
  return (
    <div className="flex items-center gap-3">
      <span className="pierre-mascot" style={{ "--size": `${size}px` }} aria-hidden="true">
        <i />
        <i />
      </span>
      <span>
        <span className="pierre-logo" style={{ fontSize: size }}>
          Pierre<span className="pierre-logo-dot">.</span>
        </span>
        {tagline ? (
          <span className="pierre-eyebrow block">{tagline}</span>
        ) : null}
      </span>
    </div>
  );
}
