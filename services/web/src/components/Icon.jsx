/** Jeu d'icônes SVG en ligne, sans dépendance externe. */

const base = {
  width: 20,
  height: 20,
  viewBox: "0 0 24 24",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.7,
  strokeLinecap: "round",
  strokeLinejoin: "round",
};

function Svg({ children, size = 20, ...rest }) {
  return (
    <svg {...base} width={size} height={size} aria-hidden="true" {...rest}>
      {children}
    </svg>
  );
}

export const Icon = {
  Inbox: (props) => (
    <Svg {...props}>
      <path d="M3 12h4l2 3h6l2-3h4" />
      <path d="M5 5h14l2 7v7H3v-7z" />
    </Svg>
  ),
  AllMail: (props) => (
    <Svg {...props}>
      <rect x="3" y="7" width="14" height="12" rx="2" />
      <path d="M3 9l7 5 7-5" />
      <path d="M7 7V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-2" />
    </Svg>
  ),
  Send: (props) => (
    <Svg {...props}>
      <path d="M22 2 11 13" />
      <path d="M22 2 15 22l-4-9-9-4z" />
    </Svg>
  ),
  Clock: (props) => (
    <Svg {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </Svg>
  ),
  Draft: (props) => (
    <Svg {...props}>
      <path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8" />
      <path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4z" />
    </Svg>
  ),
  Star: ({ filled, ...props }) => (
    <Svg {...props} fill={filled ? "#f2b705" : "none"} stroke={filled ? "#f2b705" : "currentColor"}>
      <path d="m12 2 3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1z" />
    </Svg>
  ),
  // Importance (T20) : fanion — marque un fil comme important (`$important`).
  Flag: ({ filled, ...props }) => (
    <Svg {...props} fill={filled ? "#e0a500" : "none"} stroke={filled ? "#e0a500" : "currentColor"}>
      <path d="M4 21V4" />
      <path d="M4 4h13l-2.5 4 2.5 4H4" />
    </Svg>
  ),
  Archive: (props) => (
    <Svg {...props}>
      <rect x="3" y="4" width="18" height="4" rx="1" />
      <path d="M5 8v12h14V8" />
      <path d="M10 12h4" />
    </Svg>
  ),
  Trash: (props) => (
    <Svg {...props}>
      <path d="M3 6h18" />
      <path d="M8 6V4h8v2" />
      <path d="M6 6l1 14h10l1-14" />
    </Svg>
  ),
  Search: (props) => (
    <Svg {...props}>
      <circle cx="11" cy="11" r="7" />
      <path d="m21 21-4.3-4.3" />
    </Svg>
  ),
  Compose: (props) => (
    <Svg {...props}>
      <path d="M12 5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-6" />
      <path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4z" />
    </Svg>
  ),
  Reply: (props) => (
    <Svg {...props}>
      <path d="M9 17H5a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2h-4" />
      <path d="m9 13-4 4 4 4" />
    </Svg>
  ),
  Chevron: (props) => (
    <Svg {...props}>
      <path d="m6 9 6 6 6-6" />
    </Svg>
  ),
  Back: (props) => (
    <Svg {...props}>
      <path d="M19 12H5" />
      <path d="m12 19-7-7 7-7" />
    </Svg>
  ),
  Attach: (props) => (
    <Svg {...props}>
      <path d="M21.4 11.05 12.25 20.2a5 5 0 0 1-7.07-7.07l9.2-9.19a3.5 3.5 0 0 1 4.95 4.95l-9.2 9.19a2 2 0 0 1-2.82-2.82l8.48-8.49" />
    </Svg>
  ),
  Download: (props) => (
    <Svg {...props}>
      <path d="M12 3v12" />
      <path d="m7 10 5 5 5-5" />
      <path d="M5 21h14" />
    </Svg>
  ),
  // Import (T20) : flèche vers le haut, pendant de « Download ».
  Upload: (props) => (
    <Svg {...props}>
      <path d="M12 21V9" />
      <path d="m7 14 5-5 5 5" />
      <path d="M5 3h14" />
    </Svg>
  ),
  Close: (props) => (
    <Svg {...props}>
      <path d="M18 6 6 18" />
      <path d="m6 6 12 12" />
    </Svg>
  ),
  Minimize: (props) => (
    <Svg {...props}>
      <path d="M5 12h14" />
    </Svg>
  ),
  Maximize: (props) => (
    <Svg {...props}>
      <path d="M15 3h6v6" />
      <path d="M9 21H3v-6" />
      <path d="M21 3l-7 7" />
      <path d="M3 21l7-7" />
    </Svg>
  ),
  User: (props) => (
    <Svg {...props}>
      <circle cx="12" cy="8" r="4" />
      <path d="M4 21c0-4 3.6-6 8-6s8 2 8 6" />
    </Svg>
  ),
  Refresh: (props) => (
    <Svg {...props}>
      <path d="M21 12a9 9 0 1 1-2.6-6.4" />
      <path d="M21 3v6h-6" />
    </Svg>
  ),
  Alert: (props) => (
    <Svg {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 8v4" />
      <path d="M12 16h.01" />
    </Svg>
  ),
  CloudOff: (props) => (
    <Svg {...props}>
      <path d="M6.2 9.6A4.5 4.5 0 0 0 7 18h11" />
      <path d="M19.6 17.5a4.5 4.5 0 0 0-2.4-8.3 6 6 0 0 0-9.4-3" />
      <path d="m3 3 18 18" />
    </Svg>
  ),
  Menu: (props) => (
    <Svg {...props}>
      <path d="M3 6h18" />
      <path d="M3 12h18" />
      <path d="M3 18h18" />
    </Svg>
  ),
  Panel: (props) => (
    <Svg {...props}>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <path d="M9 4v16" />
    </Svg>
  ),
  Print: (props) => (
    <Svg {...props}>
      <path d="M6 9V3h12v6" />
      <path d="M6 18H4v-6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v6h-2" />
      <rect x="6" y="14" width="12" height="7" rx="1" />
    </Svg>
  ),
  Text: (props) => (
    <Svg {...props}>
      <path d="M4 6h16" />
      <path d="M4 12h16" />
      <path d="M4 18h10" />
    </Svg>
  ),
  Image: (props) => (
    <Svg {...props}>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <circle cx="9" cy="10" r="2" />
      <path d="m4 18 5-5 3 3 4-4 4 4" />
    </Svg>
  ),
  Tag: (props) => (
    <Svg {...props}>
      <path d="M3 11V5a2 2 0 0 1 2-2h6l9 9a2 2 0 0 1 0 3l-6 6a2 2 0 0 1-3 0z" />
      <circle cx="7.5" cy="7.5" r="1.3" />
    </Svg>
  ),
  Plus: (props) => (
    <Svg {...props}>
      <path d="M12 5v14" />
      <path d="M5 12h14" />
    </Svg>
  ),
  Pencil: (props) => (
    <Svg {...props}>
      <path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4z" />
      <path d="M4 20h4" />
    </Svg>
  ),
  Check: (props) => (
    <Svg {...props}>
      <path d="m5 13 4 4L19 7" />
    </Svg>
  ),
  Filter: (props) => (
    <Svg {...props}>
      <path d="M3 5h18" />
      <path d="M6 12h12" />
      <path d="M10 19h4" />
    </Svg>
  ),
  Bold: (props) => (
    <Svg {...props}>
      <path d="M7 4h6a4 4 0 0 1 0 8H7z" />
      <path d="M7 12h7a4 4 0 0 1 0 8H7z" />
    </Svg>
  ),
  Italic: (props) => (
    <Svg {...props}>
      <path d="M19 4h-9" />
      <path d="M14 20H5" />
      <path d="M15 4 9 20" />
    </Svg>
  ),
  Underline: (props) => (
    <Svg {...props}>
      <path d="M6 4v6a6 6 0 0 0 12 0V4" />
      <path d="M5 20h14" />
    </Svg>
  ),
  Link: (props) => (
    <Svg {...props}>
      <path d="M10 13a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1" />
      <path d="M14 11a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1" />
    </Svg>
  ),
  Bullets: (props) => (
    <Svg {...props}>
      <path d="M9 6h12" />
      <path d="M9 12h12" />
      <path d="M9 18h12" />
      <circle cx="4" cy="6" r="1" />
      <circle cx="4" cy="12" r="1" />
      <circle cx="4" cy="18" r="1" />
    </Svg>
  ),
  Numbered: (props) => (
    <Svg {...props}>
      <path d="M10 6h11" />
      <path d="M10 12h11" />
      <path d="M10 18h11" />
      <path d="M4 5h1v4" />
      <path d="M3 9h3" />
      <path d="M3 14h3l-3 4h3" />
    </Svg>
  ),
  Undo: (props) => (
    <Svg {...props}>
      <path d="M9 14 4 9l5-5" />
      <path d="M4 9h11a6 6 0 0 1 0 12h-4" />
    </Svg>
  ),
  Redo: (props) => (
    <Svg {...props}>
      <path d="m15 14 5-5-5-5" />
      <path d="M20 9H9a6 6 0 0 0 0 12h4" />
    </Svg>
  ),
  // Mise en attente (T15) : lune — le fil disparaît jusqu'à son échéance.
  Snooze: (props) => (
    <Svg {...props}>
      <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" />
    </Svg>
  ),
  // Ignorer un fil (T15) : cloche barrée.
  BellOff: (props) => (
    <Svg {...props}>
      <path d="M13.73 21a2 2 0 0 1-3.46 0" />
      <path d="M18.63 13A17.89 17.89 0 0 1 18 8" />
      <path d="M6.26 6.26A5.86 5.86 0 0 0 6 8c0 7-3 9-3 9h14" />
      <path d="M18 8a6 6 0 0 0-9.33-5" />
      <path d="m2 2 20 20" />
    </Svg>
  ),
  // Notifications bureau (T20) : cloche active, posée à côté de sa variante barrée.
  Bell: (props) => (
    <Svg {...props}>
      <path d="M13.73 21a2 2 0 0 1-3.46 0" />
      <path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" />
    </Svg>
  ),
  // Réglages (T16) : engrenage.
  Settings: (props) => (
    <Svg {...props}>
      <path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z" />
      <circle cx="12" cy="12" r="3" />
    </Svg>
  ),
  // Tri de la liste (T16) : flèches montante et descendante.
  Sort: (props) => (
    <Svg {...props}>
      <path d="m3 16 4 4 4-4" />
      <path d="M7 20V4" />
      <path d="m21 8-4-4-4 4" />
      <path d="M17 4v16" />
    </Svg>
  ),
};

export default Icon;
