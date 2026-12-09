/**
 * Raccourcis clavier (T19) : schéma « lettres seules » façon Gmail, **activable**
 * dans les Réglages (WCAG 2.2, SC 2.1.4 sur les raccourcis à une touche).
 *
 * Deux familles bien séparées :
 *  - les commandes **globales** (composer, rechercher, aide, annuler, navigation
 *    `j`/`k`), gérées au niveau de l'espace de travail ;
 *  - les commandes **de ligne** (sélectionner, archiver, étoile, lu/non lu,
 *    supprimer), gérées par la ligne focalisée elle-même.
 *
 * Aucune commande globale ne se déclenche pendant une **édition de texte** :
 * c'est la règle qui distingue la saisie des commandes.
 */

/** Groupes affichés dans l'aide intégrée et les Réglages. */
export const SHORTCUT_GROUPS = [
  {
    title: "Navigation",
    items: [
      { keys: ["j"], label: "Conversation suivante" },
      { keys: ["k"], label: "Conversation précédente" },
      { keys: ["Entrée"], label: "Ouvrir la conversation" },
      { keys: ["u"], label: "Revenir à la liste" },
      { keys: ["Échap"], label: "Fermer la conversation ou un menu" },
    ],
  },
  {
    title: "Rédiger",
    items: [
      { keys: ["c"], label: "Nouveau message" },
      { keys: ["r"], label: "Répondre" },
      { keys: ["a"], label: "Répondre à tous" },
      { keys: ["f"], label: "Transférer" },
    ],
  },
  {
    title: "Classer",
    items: [
      { keys: ["x"], label: "Sélectionner la conversation" },
      { keys: ["e"], label: "Archiver" },
      { keys: ["s"], label: "Ajouter ou retirer l’étoile" },
      { keys: ["u"], label: "Marquer lu ou non lu (ligne focalisée)" },
      { keys: ["#"], label: "Supprimer définitivement" },
    ],
  },
  {
    title: "Rechercher et annuler",
    items: [
      { keys: ["/"], label: "Aller à la recherche" },
      { keys: ["z"], label: "Annuler la dernière action" },
      { keys: ["?"], label: "Afficher cette aide" },
    ],
  },
];

/** Vrai si l'évènement vient d'un champ de saisie : pas de commande globale. */
export function isTypingTarget(target) {
  if (!target) return false;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  return Boolean(target.isContentEditable);
}

/** Un dialogue modal est-il ouvert ? Les raccourcis globaux se taisent alors. */
export function modalOpen() {
  return Boolean(
    document.querySelector('[role="dialog"][aria-modal="true"],[role="alertdialog"]')
  );
}

/**
 * Déplace le focus vers la conversation suivante (`delta` > 0) ou précédente
 * dans la liste. Sans ligne focalisée, on entre par le haut (ou le bas) de la
 * liste. Renvoie `false` s'il n'y a aucune ligne à atteindre.
 */
export function moveThreadFocus(delta) {
  const rows = Array.from(document.querySelectorAll("[data-thread-row]"));
  if (!rows.length) return false;
  const current = document.activeElement?.closest?.("[data-thread-row]");
  let index = rows.indexOf(current);
  if (index === -1) index = delta > 0 ? -1 : rows.length;
  const next = Math.min(rows.length - 1, Math.max(0, index + delta));
  rows[next].focus();
  rows[next].scrollIntoView({ block: "nearest" });
  return true;
}
