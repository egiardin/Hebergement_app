/**
 * Règles de classement (T17) : vocabulaire et aides pures partagés par l'écran.
 *
 * Le serveur porte la vérité (validation, génération Sieve, évaluation) ; ce
 * module n'expose que les libellés, la fabrique de règles et la mise en forme du
 * payload attendu par `PUT /mail/filters` (champs stricts : aucun champ local ne
 * doit fuiter, sinon le serveur répond 422).
 */

export const CONDITION_FIELDS = [
  { value: "from", label: "Expéditeur", kind: "text" },
  { value: "to", label: "Destinataire", kind: "text" },
  { value: "cc", label: "Copie", kind: "text" },
  { value: "subject", label: "Objet", kind: "text" },
  { value: "body", label: "Corps", kind: "text" },
  { value: "size_over", label: "Taille supérieure à", kind: "size" },
  { value: "size_under", label: "Taille inférieure à", kind: "size" },
];

export const CONDITION_OPS = [
  { value: "contains", label: "contient" },
  { value: "is", label: "est exactement" },
  { value: "not_contains", label: "ne contient pas" },
  { value: "not_is", label: "n’est pas" },
];

export const ACTION_TYPES = [
  { value: "move", label: "Déplacer vers", target: "folder" },
  { value: "label", label: "Étiqueter", target: "folder" },
  { value: "mark_read", label: "Marquer comme lu", target: null },
  { value: "star", label: "Marquer d’une étoile", target: null },
  { value: "delete", label: "Supprimer", target: null },
  { value: "forward", label: "Transférer à", target: "email" },
];

export function fieldMeta(field) {
  return CONDITION_FIELDS.find((item) => item.value === field) || CONDITION_FIELDS[0];
}

export function actionMeta(type) {
  return ACTION_TYPES.find((item) => item.value === type) || ACTION_TYPES[0];
}

/** Un critère « taille » n'a pas d'opérateur : `> N` ou `< N` seulement. */
export function usesOperator(field) {
  return field !== "size_over" && field !== "size_under";
}

export function emptyCondition() {
  return { field: "from", op: "contains", value: "" };
}

export function emptyAction() {
  return { type: "move", value: "" };
}

/**
 * Nouvelle règle. On **ne** fixe pas d'identifiant : le serveur en attribue un
 * stable (`r1`, `r2`, …) au premier enregistrement, ce qui évite toute collision
 * avec les règles déjà posées ailleurs.
 */
export function newRule() {
  return {
    key: `rule-${Math.random().toString(36).slice(2, 10)}`,
    id: null,
    name: "",
    enabled: true,
    match: "all",
    conditions: [emptyCondition()],
    actions: [emptyAction()],
  };
}

/** Règle reçue du serveur, dotée d'une clé locale stable pour React. */
export function fromServer(rule, index) {
  return {
    key: `rule-${rule.id || index}-${index}`,
    id: rule.id || null,
    name: rule.name || "",
    enabled: rule.enabled !== false,
    match: rule.match === "any" ? "any" : "all",
    conditions: (rule.conditions || []).map((condition) => ({
      field: condition.field,
      op: condition.op || "contains",
      value: String(condition.value ?? ""),
    })),
    actions: (rule.actions || []).map((action) => ({
      type: action.type,
      value: String(action.value ?? ""),
    })),
  };
}

/** Payload strict d'une règle : uniquement les champs du contrat §5. */
export function rulePayload(rule) {
  return {
    id: rule.id || null,
    name: rule.name.trim(),
    enabled: rule.enabled !== false,
    match: rule.match === "any" ? "any" : "all",
    conditions: rule.conditions.map((condition) => ({
      field: condition.field,
      op: usesOperator(condition.field) ? condition.op || "contains" : "contains",
      value: String(condition.value ?? "").trim(),
    })),
    actions: rule.actions.map((action) => ({
      type: action.type,
      value: actionMeta(action.type).target
        ? String(action.value ?? "").trim()
        : "",
    })),
  };
}

export function rulesPayload(rules) {
  return { rules: rules.map(rulePayload) };
}

/** Portée d'un blocage d'expéditeur : adresse exacte ou domaine entier. */
export const BLOCK_SCOPES = [
  { value: "address", label: "Adresse exacte" },
  { value: "domain", label: "Domaine entier" },
];

/** Nouvelle entrée de blocage (l'identifiant est attribué par le serveur). */
export function newBlock() {
  return {
    key: `block-${Math.random().toString(36).slice(2, 10)}`,
    id: null,
    scope: "address",
    value: "",
  };
}

/** Entrée de blocage reçue du serveur, dotée d'une clé locale stable pour React. */
export function blockFromServer(block, index) {
  return {
    key: `block-${block.id || index}-${index}`,
    id: block.id || null,
    scope: block.scope === "domain" ? "domain" : "address",
    value: String(block.value ?? ""),
  };
}

/** Payload strict d'un blocage : uniquement `id`, `scope`, `value`. */
export function blocksPayload(blocks) {
  return {
    blocks: blocks.map((block) => ({
      id: block.id || null,
      scope: block.scope === "domain" ? "domain" : "address",
      value: String(block.value ?? "").trim(),
    })),
  };
}

/** Taille lisible pour un critère exprimé en octets. */
export function formatSize(value) {
  const bytes = Number.parseInt(value, 10);
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 o";
  const units = ["o", "Ko", "Mo", "Go"];
  let index = 0;
  let size = bytes;
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024;
    index += 1;
  }
  const rounded = index === 0 ? size : Math.round(size * 10) / 10;
  return `${rounded} ${units[index]}`;
}

/** Résumé lisible d'un critère, pour la carte repliée. */
export function conditionText(condition) {
  const meta = fieldMeta(condition.field);
  if (!usesOperator(condition.field)) {
    return `${meta.label} ${formatSize(condition.value)}`;
  }
  const op = CONDITION_OPS.find((item) => item.value === condition.op) || CONDITION_OPS[0];
  return `${meta.label} ${op.label} « ${condition.value} »`;
}

/** Résumé lisible d'une action, pour la carte repliée. */
export function actionText(action, folderName, roleName) {
  const meta = actionMeta(action.type);
  if (action.type === "move" || action.type === "label") {
    return `${meta.label} ${folderName(action.value) || "—"}`;
  }
  if (action.type === "delete") {
    return `Supprimer (${roleName("trash") || "Corbeille"})`;
  }
  if (action.type === "forward") {
    return `${meta.label} ${action.value}`;
  }
  return meta.label;
}
