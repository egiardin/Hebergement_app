/**
 * Catalogue des cartes du Dashboard (V1).
 *
 * L'ordre de ce tableau est l'**ordre par défaut** des cartes. Chaque carte
 * porte un **identifiant stable** (`id`) — utilisé comme clé de rendu et comme
 * référence — afin qu'en V2 des préférences **par utilisateur et par hôtel**
 * puissent fournir un autre ordre sans changer le code des cartes. L'identifiant
 * doit correspondre à une vue déclarée dans `CARD_VIEWS` (DashboardPage).
 */
export const CARD_CATALOG = [
  { id: "activity", title: "Visites avec action" },
  { id: "actions", title: "Actions sur le site" },
  { id: "ai-services", title: "Services IA observés" },
  { id: "ai-content", title: "Contenus consultés par les IA" },
];
