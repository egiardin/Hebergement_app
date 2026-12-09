import { useEffect, useRef } from "react";

/**
 * Gestion du focus pour les surfaces qui prennent la main (T19) : dialogues,
 * tiroirs et menus. L'objectif WCAG 2.2 est double — quand une surface s'ouvre,
 * le focus entre dedans ; quand elle se ferme, le focus **revient** à l'élément
 * qui l'a déclenchée. `Échap` ferme toujours.
 */

const FOCUSABLE_SELECTOR =
  'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';

/** Éléments interactifs visibles d'un conteneur, dans l'ordre du DOM. */
export function focusables(node) {
  if (!node) return [];
  return Array.from(node.querySelectorAll(FOCUSABLE_SELECTOR)).filter(
    (element) =>
      !element.hasAttribute("aria-hidden") &&
      (element.offsetWidth > 0 || element.offsetHeight > 0 || element === document.activeElement)
  );
}

/**
 * Donne le focus au premier élément utile, puis le rend au déclencheur à la
 * fermeture. Quand `trap` est vrai (dialogue, tiroir), la tabulation reste dans
 * la surface ; quand `arrows` est vrai (menu), les flèches parcourent les
 * `menuitem`. La fonction de fermeture est lue via une référence : l'effet ne
 * se relance qu'à l'ouverture ou à la fermeture, jamais à chaque rendu.
 */
export function useFocusScope(active, containerRef, onClose, options = {}) {
  const { trap = false, arrows = false, restore = true, initial = null, escape = true } = options;
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    if (!active) return undefined;
    const node = containerRef.current;
    if (!node) return undefined;
    const previous = document.activeElement;

    const items = () =>
      arrows
        ? Array.from(node.querySelectorAll('[role^="menuitem"]')).filter(
            (element) => element.offsetParent !== null
          )
        : focusables(node);

    // Point d'entrée : un élément désigné (`initial`) prime, sinon le premier
    // élément utile de la surface.
    const preferred = initial ? node.querySelector(initial) : null;
    const first = preferred || items()[0];
    (first || node).focus?.();

    const onKey = (event) => {
      if (escape && event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        closeRef.current?.();
        return;
      }
      if (
        arrows &&
        (event.key === "ArrowDown" ||
          event.key === "ArrowUp" ||
          event.key === "Home" ||
          event.key === "End")
      ) {
        const list = items();
        if (!list.length) return;
        event.preventDefault();
        event.stopPropagation();
        const index = list.indexOf(document.activeElement);
        let next;
        if (event.key === "Home") next = 0;
        else if (event.key === "End") next = list.length - 1;
        else next = event.key === "ArrowDown" ? index + 1 : index - 1;
        next = (next + list.length) % list.length;
        list[next].focus();
        return;
      }
      if (!trap || event.key !== "Tab") return;
      const list = items();
      if (!list.length) {
        event.preventDefault();
        node.focus?.();
        return;
      }
      const firstEl = list[0];
      const lastEl = list[list.length - 1];
      if (event.shiftKey && document.activeElement === firstEl) {
        event.preventDefault();
        event.stopPropagation();
        lastEl.focus();
      } else if (!event.shiftKey && document.activeElement === lastEl) {
        event.preventDefault();
        event.stopPropagation();
        firstEl.focus();
      }
    };

    node.addEventListener("keydown", onKey);
    return () => {
      node.removeEventListener("keydown", onKey);
      if (restore && previous && typeof previous.focus === "function") previous.focus();
    };
  }, [active, containerRef, trap, arrows, restore]);
}
