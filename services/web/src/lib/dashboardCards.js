/**
 * Catalogue des cartes du Dashboard (V1).
 *
 * L'ordre de ce tableau est l'**ordre par défaut** des cartes. Chaque carte
 * porte un **identifiant stable** (`id`) — utilisé comme clé de rendu et comme
 * référence — afin qu'en V2 des préférences **par utilisateur et par hôtel**
 * puissent fournir un autre ordre sans changer le code des cartes.
 */
export const CARD_CATALOG = [
  { id: "visits", title: "Visites du site" },
  { id: "actions", title: "Visites avec action" },
  { id: "sources", title: "Provenance des visiteurs" },
  { id: "ai", title: "Services IA et contenus demandés" },
];
