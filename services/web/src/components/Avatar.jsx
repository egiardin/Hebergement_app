import { initials } from "../lib/format.js";

const SIZES = {
  sm: "h-8 w-8 text-[11px]",
  md: "h-10 w-10 text-xs",
  lg: "h-12 w-12 text-sm",
};

/** Pastille d'initiales colorée par boîte mail. */
export default function Avatar({ person, color = "#568b47", size = "md", className = "" }) {
  return (
    <span
      className={`inline-flex flex-none items-center justify-center rounded-full font-extrabold text-white ${SIZES[size]} ${className}`}
      style={{ backgroundColor: color }}
      title={person?.email || ""}
    >
      {initials(person)}
    </span>
  );
}
