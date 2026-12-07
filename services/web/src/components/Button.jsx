/** Bouton pilule Pierre (variantes primary / dark / ghost). */
const VARIANTS = {
  primary:
    "bg-forest text-white shadow-primary hover:bg-forest-dark hover:-translate-y-0.5",
  dark: "bg-ink text-white hover:shadow-hover hover:-translate-y-0.5",
  ghost:
    "bg-white text-ink border border-border-input hover:border-forest hover:text-forest",
  quiet: "bg-transparent text-muted hover:bg-soft hover:text-forest-dark",
};

export default function Button({
  variant = "primary",
  className = "",
  type = "button",
  children,
  ...rest
}) {
  return (
    <button
      type={type}
      className={`inline-flex min-h-[43px] items-center justify-center gap-2 rounded-full border border-transparent px-[18px] py-2.5 text-[13px] font-bold tracking-[-0.015em] transition disabled:cursor-not-allowed disabled:opacity-50 ${VARIANTS[variant]} ${className}`}
      {...rest}
    >
      {children}
    </button>
  );
}
