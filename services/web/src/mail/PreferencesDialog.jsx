import { useEffect, useRef, useState } from "react";

import Icon from "../components/Icon.jsx";
import ShortcutsHelp from "../components/ShortcutsHelp.jsx";
import { api } from "../lib/api.js";
import { useFocusScope } from "../lib/focus.js";
import { formatSize, isoFromLocalInput, localDateTimeValue } from "../lib/format.js";
import { DENSITY_OPTIONS, SORT_OPTIONS } from "../lib/prefs.js";
import { newTemplate } from "../lib/templates.js";
import { useMail, signaturePhotoPath } from "./MailProvider.jsx";

/**
 * Réglages d'une **adresse** : nom affiché, couleur d'étiquette, signature et
 * photo de signature. Chaque adresse est indépendante — enregistrer ici ne
 * touche aucune autre (`PATCH /mail/accounts/{id}/settings`, persisté côté
 * serveur). La photo, elle, part **depuis l'ordinateur** (le navigateur
 * n'envoie aucun identifiant Drive) et s'applique immédiatement.
 */
function AddressForm({ account, onSave, onUploadPhoto, onRemovePhoto }) {
  const [name, setName] = useState(account.display_name || "");
  const [color, setColor] = useState(account.color_tag || "#18181b");
  const [signature, setSignature] = useState(account.signature_html || "");
  // Photo de signature : réglage **absent** pour un hôtel client (`eligible`
  // faux) — le réglage n'est alors pas rendu du tout.
  const photoEligible = Boolean(account.signature_photo?.eligible);
  const currentPhotoId = account.signature_photo?.file_id || "";
  const [photoSrc, setPhotoSrc] = useState(null);
  const [photoStatus, setPhotoStatus] = useState("idle");
  const [photoError, setPhotoError] = useState("");
  const [status, setStatus] = useState("idle");
  const [message, setMessage] = useState("");

  // L'adresse a changé (rechargement) : on réactualise le formulaire.
  useEffect(() => {
    setName(account.display_name || "");
    setColor(account.color_tag || "#18181b");
    setSignature(account.signature_html || "");
    setStatus("idle");
    setMessage("");
  }, [account.id, account.display_name, account.color_tag, account.signature_html]);

  // Vignette de la photo active : chargée par la **session** (`api.downloadBlob`)
  // puis posée en URL d'objet — un `src` nu vers l'API renverrait un 401. L'URL
  // est **libérée** au changement de photo, de boîte ou à la fermeture.
  useEffect(() => {
    if (!photoEligible || !currentPhotoId) {
      setPhotoSrc(null);
      return undefined;
    }
    let active = true;
    let objectUrl = null;
    api
      .downloadBlob(signaturePhotoPath(account.id))
      .then(({ blob }) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setPhotoSrc(objectUrl);
      })
      .catch(() => {
        if (active) setPhotoSrc(null);
      });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [photoEligible, account.id, currentPhotoId]);

  const pickPhoto = async (event) => {
    const file = event.target.files?.[0];
    // On vide l'input pour qu'un nouveau choix du **même** fichier déclenche
    // bien l'événement (remplacement après une tentative échouée).
    event.target.value = "";
    if (!file) return;
    setPhotoStatus("uploading");
    setPhotoError("");
    try {
      await onUploadPhoto(account.id, file);
      setPhotoStatus("idle");
    } catch (failure) {
      setPhotoStatus("error");
      setPhotoError(failure?.detail || "La photo n’a pas pu être envoyée.");
    }
  };

  const removePhoto = async () => {
    setPhotoStatus("uploading");
    setPhotoError("");
    try {
      await onRemovePhoto(account.id);
      setPhotoStatus("idle");
    } catch (failure) {
      setPhotoStatus("error");
      setPhotoError(failure?.detail || "La photo n’a pas pu être retirée.");
    }
  };

  const currentName = account.display_name || "";
  const currentColor = (account.color_tag || "").toLowerCase();
  const currentSignature = account.signature_html || "";
  const dirty =
    name !== currentName ||
    color.toLowerCase() !== currentColor ||
    signature !== currentSignature;

  const save = async (event) => {
    event.preventDefault();
    if (!name.trim()) {
      setStatus("error");
      setMessage("Le nom d’affichage est obligatoire.");
      return;
    }
    setStatus("saving");
    setMessage("");
    try {
      await onSave(account.id, {
        display_name: name.trim(),
        color_tag: color,
        signature_html: signature,
      });
      setStatus("saved");
    } catch (failure) {
      setStatus("error");
      setMessage(failure?.detail || "L’enregistrement a échoué.");
    }
  };

  return (
    <form onSubmit={save} className="rounded-card border border-line bg-white p-3">
      <div className="flex items-center gap-2">
        <span
          className="h-3 w-3 flex-none rounded-full"
          style={{ backgroundColor: color }}
          aria-hidden="true"
        />
        <span className="min-w-0 flex-1 truncate text-xs font-bold text-ink">
          {account.address}
        </span>
      </div>

      <label className="mt-3 block text-[11px] font-bold uppercase tracking-wide text-muted">
        Nom affiché
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          className="mt-1 w-full rounded-input border border-border-input bg-surface-warm px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink outline-none focus:border-forest"
        />
      </label>

      <div className="mt-3 flex items-end gap-3">
        <label className="block text-[11px] font-bold uppercase tracking-wide text-muted">
          Couleur
          <input
            type="color"
            value={color}
            onChange={(event) => setColor(event.target.value)}
            aria-label={`Couleur de ${account.address}`}
            className="mt-1 block h-9 w-14 cursor-pointer rounded-input border border-border-input bg-surface-warm"
          />
        </label>
        <span className="pb-1 text-[11px] text-muted">{color}</span>
      </div>

      <label className="mt-3 block text-[11px] font-bold uppercase tracking-wide text-muted">
        Signature (HTML)
        <textarea
          value={signature}
          onChange={(event) => setSignature(event.target.value)}
          rows={3}
          placeholder="<p>Cordialement,</p>"
          className="mt-1 w-full rounded-input border border-border-input bg-surface-warm px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink outline-none focus:border-forest"
        />
      </label>

      {photoEligible ? (
        <div className="mt-3">
          <span className="block text-[11px] font-bold uppercase tracking-wide text-muted">
            Photo de signature
          </span>
          <div className="mt-1 flex items-center gap-3">
            {currentPhotoId && photoSrc ? (
              <img
                src={photoSrc}
                alt="Aperçu de la photo de signature"
                className="h-12 w-12 flex-none rounded-input border border-line bg-surface-warm object-cover"
              />
            ) : null}
            <input
              type="file"
              accept="image/png,image/jpeg"
              onChange={pickPhoto}
              aria-label={`Photo de signature de ${account.address}`}
              className="min-w-0 flex-1 text-xs text-ink file:mr-2 file:rounded-full file:border file:border-border-nav file:bg-white file:px-3 file:py-1.5 file:text-xs file:font-bold file:text-ink hover:file:border-forest hover:file:text-forest"
            />
            {currentPhotoId ? (
              <button
                type="button"
                onClick={removePhoto}
                disabled={photoStatus === "uploading"}
                className="flex-none rounded-full border border-border-nav px-3 py-1.5 text-xs font-bold text-ink transition hover:border-forest hover:text-forest disabled:opacity-40"
              >
                Retirer
              </button>
            ) : null}
          </div>
          <p className="mt-1 text-[11px] text-muted">
            PNG ou JPEG depuis ton ordinateur (2 Mo max), une photo active par adresse. Choisir un
            fichier <span className="font-bold text-ink">ajoute</span> ou{" "}
            <span className="font-bold text-ink">remplace</span> la photo&nbsp;; « Retirer » la
            supprime. La photo part
            <span className="font-bold text-ink"> inline </span>
            dans les messages&nbsp;: le destinataire la voit sans accès au dossier Drive.
          </p>
          {photoStatus === "uploading" ? (
            <p className="mt-1 text-[11px] text-muted">Envoi de la photo…</p>
          ) : null}
          {photoStatus === "error" ? (
            <p className="mt-1 text-[11px] font-bold text-status-err">{photoError}</p>
          ) : null}
        </div>
      ) : null}

      <div className="mt-3 flex items-center gap-2">
        <button
          type="submit"
          disabled={!dirty || status === "saving"}
          className="rounded-full border border-border-nav px-3 py-1.5 text-xs font-bold text-ink transition hover:border-forest hover:text-forest disabled:opacity-40"
        >
          {status === "saving" ? "Enregistrement…" : "Enregistrer"}
        </button>
        {status === "saved" ? (
          <span className="flex items-center gap-1 text-xs font-bold text-forest-dark">
            <Icon.Check size={13} /> Enregistré
          </span>
        ) : null}
        {status === "error" ? (
          <span className="text-xs font-bold text-status-err">{message}</span>
        ) : null}
      </div>
    </form>
  );
}

/**
 * Répondeur d'absence d'une adresse (T17). La réponse automatique est écrite
 * **côté serveur** (singleton `VacationResponse`, RFC 9073) : elle part même
 * navigateur fermé. Les bornes sont optionnelles ; désactiver efface aussi le
 * contenu. Les messages déjà marqués automatiques (`Auto-Submitted`) ne
 * déclenchent aucune réponse — pas de boucle entre deux répondeurs.
 */
function VacationForm({ account }) {
  const [loading, setLoading] = useState(true);
  const [isEnabled, setIsEnabled] = useState(false);
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [subject, setSubject] = useState("");
  const [textBody, setTextBody] = useState("");
  const [status, setStatus] = useState("idle");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError("");
    api
      .get(`/mail/vacation?mailbox_id=${account.id}`)
      .then((data) => {
        if (!alive) return;
        const vacation = data.vacation || {};
        setIsEnabled(Boolean(vacation.is_enabled));
        setFromDate(vacation.from_date ? localDateTimeValue(new Date(vacation.from_date)) : "");
        setToDate(vacation.to_date ? localDateTimeValue(new Date(vacation.to_date)) : "");
        setSubject(vacation.subject || "");
        setTextBody(vacation.text_body || "");
      })
      .catch((failure) => {
        if (alive) setError(failure?.detail || "Le répondeur n’a pas pu être chargé.");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [account.id]);

  const save = async () => {
    setStatus("saving");
    setError("");
    setMessage("");
    try {
      const data = await api.put(`/mail/vacation?mailbox_id=${account.id}`, {
        is_enabled: isEnabled,
        from_date: isEnabled ? isoFromLocalInput(fromDate) : null,
        to_date: isEnabled ? isoFromLocalInput(toDate) : null,
        subject: isEnabled ? subject : "",
        text_body: isEnabled ? textBody : "",
      });
      const vacation = data.vacation || {};
      setIsEnabled(Boolean(vacation.is_enabled));
      setStatus("saved");
      setMessage(
        vacation.is_enabled
          ? "Répondeur activé."
          : "Répondeur désactivé."
      );
    } catch (failure) {
      setStatus("idle");
      setError(failure?.detail || "L’enregistrement du répondeur a échoué.");
    }
  };

  const fieldClass =
    "mt-1 w-full rounded-input border border-border-input bg-surface-warm px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink outline-none focus:border-forest";

  return (
    <div className="rounded-card border border-line bg-white p-3">
      <label className="flex items-center gap-2.5">
        <input
          type="checkbox"
          checked={isEnabled}
          onChange={(event) => {
            setIsEnabled(event.target.checked);
            setStatus("idle");
            setMessage("");
          }}
          className="h-4 w-4 accent-[#568B47]"
        />
        <span className="min-w-0 flex-1 truncate text-xs font-bold text-ink">
          {account.address}
        </span>
      </label>

      {loading ? (
        <p className="mt-2 text-xs text-muted">Chargement…</p>
      ) : isEnabled ? (
        <>
          <div className="mt-3 grid grid-cols-2 gap-2">
            <label className="block text-[11px] font-bold uppercase tracking-wide text-muted">
              Début (optionnel)
              <input
                type="datetime-local"
                value={fromDate}
                onChange={(event) => setFromDate(event.target.value)}
                className={fieldClass}
              />
            </label>
            <label className="block text-[11px] font-bold uppercase tracking-wide text-muted">
              Fin (optionnel)
              <input
                type="datetime-local"
                value={toDate}
                onChange={(event) => setToDate(event.target.value)}
                className={fieldClass}
              />
            </label>
          </div>
          <label className="mt-3 block text-[11px] font-bold uppercase tracking-wide text-muted">
            Objet
            <input
              value={subject}
              onChange={(event) => setSubject(event.target.value)}
              placeholder="Absent du bureau"
              className={fieldClass}
            />
          </label>
          <label className="mt-3 block text-[11px] font-bold uppercase tracking-wide text-muted">
            Message
            <textarea
              value={textBody}
              onChange={(event) => setTextBody(event.target.value)}
              rows={3}
              placeholder="Je suis absent et je répondrai à mon retour."
              className={fieldClass}
            />
          </label>
        </>
      ) : (
        <p className="mt-2 text-xs text-muted">
          Aucune réponse automatique n’est envoyée actuellement.
        </p>
      )}

      <div className="mt-3 flex items-center gap-2">
        <button
          type="button"
          onClick={save}
          disabled={loading || status === "saving"}
          className="rounded-full border border-border-nav px-3 py-1.5 text-xs font-bold text-ink transition hover:border-forest hover:text-forest disabled:opacity-40"
        >
          {status === "saving"
            ? "Enregistrement…"
            : isEnabled
              ? "Activer le répondeur"
              : "Désactiver le répondeur"}
        </button>
        {message ? (
          <span className="flex items-center gap-1 text-xs font-bold text-forest-dark">
            <Icon.Check size={13} /> {message}
          </span>
        ) : null}
      </div>
      {error ? (
        <p className="mt-2 text-xs font-bold text-status-err">{error}</p>
      ) : null}
      <p className="mt-2 text-[11px] text-muted">
        Le répondeur ignore les messages déjà marqués automatiques&nbsp;: deux
        répondeurs ne peuvent pas s’entre-répondre.
      </p>
    </div>
  );
}

/**
 * Modèles de réponse personnels (T17). Ils vivent dans le stockage local, par
 * utilisateur (comme les préférences d'affichage) : rien n'est envoyé au serveur.
 * Un modèle est un point de départ — une fois inséré dans une rédaction, il reste
 * éditable librement.
 */
function TemplateCard({ template, onPatch, onRemove }) {
  const fieldClass =
    "mt-1 w-full rounded-input border border-border-input bg-surface-warm px-3 py-2 text-sm font-normal normal-case tracking-normal text-ink outline-none focus:border-forest";
  return (
    <div className="rounded-card border border-line bg-white p-3">
      <div className="flex items-center gap-2">
        <input
          value={template.name}
          onChange={(event) => onPatch({ name: event.target.value })}
          placeholder="Nom du modèle"
          aria-label="Nom du modèle"
          className="min-w-0 flex-1 rounded-input border border-border-input bg-surface-warm px-2 py-1.5 text-xs text-ink outline-none focus:border-forest"
        />
        <button
          type="button"
          onClick={onRemove}
          aria-label={`Supprimer le modèle ${template.name || ""}`.trim()}
          className="flex h-7 w-7 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-status-err"
        >
          <Icon.Trash size={15} />
        </button>
      </div>
      <label className="mt-2 block text-[11px] font-bold uppercase tracking-wide text-muted">
        Objet (optionnel)
        <input
          value={template.subject}
          onChange={(event) => onPatch({ subject: event.target.value })}
          placeholder="Confirmation de réservation"
          className={fieldClass}
        />
      </label>
      <label className="mt-2 block text-[11px] font-bold uppercase tracking-wide text-muted">
        Corps
        <textarea
          value={template.body}
          onChange={(event) => onPatch({ body: event.target.value })}
          rows={4}
          placeholder="Bonjour,&#10;&#10;Nous confirmons votre réservation."
          className={fieldClass}
        />
      </label>
    </div>
  );
}

function TemplatesSection() {
  const { templates, setTemplates } = useMail();
  const patch = (id, values) =>
    setTemplates((current) =>
      current.map((template) => (template.id === id ? { ...template, ...values } : template))
    );
  const remove = (id) =>
    setTemplates((current) => current.filter((template) => template.id !== id));

  return (
    <section className="mt-6">
      <h3 className="pierre-eyebrow">Modèles de réponse</h3>
      <p className="mt-1 text-xs text-muted">
        Des textes prêts à insérer dans une rédaction. Ils sont personnels&nbsp;: ils suivent ton
        compte sur ce poste. Une fois inséré, un modèle reste modifiable.
      </p>
      <div className="mt-3 flex flex-col gap-3">
        {templates.length ? (
          templates.map((template) => (
            <TemplateCard
              key={template.id}
              template={template}
              onPatch={(values) => patch(template.id, values)}
              onRemove={() => remove(template.id)}
            />
          ))
        ) : (
          <p className="text-xs text-muted">Aucun modèle pour l’instant.</p>
        )}
        <button
          type="button"
          onClick={() => setTemplates((current) => [...current, newTemplate()])}
          className="flex items-center justify-center gap-1.5 rounded-card border border-dashed border-line bg-white px-3 py-2 text-xs font-bold text-forest transition hover:border-forest"
        >
          <Icon.Plus size={14} /> Ajouter un modèle
        </button>
      </div>
    </section>
  );
}

/**
 * Mode hors connexion (T18, tranche B). **Opt-in** : tant que l'interrupteur
 * n'est pas activé, rien n'est conservé localement. Le réglage « appareil
 * partagé » bascule la copie locale **en mémoire** — elle est vidée à la
 * fermeture de l'onglet.
 */
function OfflineSection() {
  const { prefs, setPref, offline, purgeOffline } = useMail();
  const [purging, setPurging] = useState(false);
  const enabled = Boolean(prefs.offline);
  const shared = Boolean(prefs.sharedDevice);

  const empty = async () => {
    setPurging(true);
    try {
      await purgeOffline();
    } finally {
      setPurging(false);
    }
  };

  return (
    <section className="mt-6">
      <h3 className="pierre-eyebrow">Hors connexion</h3>
      <p className="mt-1 text-xs text-muted">
        Conserve sur cet appareil les conversations et pièces jointes déjà ouvertes, pour les
        consulter sans réseau. Les actions de classement et les brouillons écrits hors connexion
        partent automatiquement à la reconnexion&nbsp;: aucun envoi n'est mis en attente.
      </p>

      <label className="mt-3 flex cursor-pointer items-center gap-2.5 rounded-input px-2 py-2 text-sm text-ink transition hover:bg-white">
        <input
          type="checkbox"
          checked={enabled}
          onChange={(event) => setPref("offline", event.target.checked)}
          className="h-4 w-4 accent-[#568B47]"
        />
        <span className="min-w-0 flex-1">Conserver les messages hors connexion</span>
      </label>

      {enabled ? (
        <div className="mt-1 rounded-card border border-line bg-white p-3">
          <label className="flex cursor-pointer items-center gap-2.5 text-sm text-ink">
            <input
              type="checkbox"
              checked={shared}
              onChange={(event) => setPref("sharedDevice", event.target.checked)}
              className="h-4 w-4 accent-[#568B47]"
            />
            <span className="min-w-0 flex-1">Appareil partagé</span>
          </label>
          <p className="mt-1 pl-6 text-[11px] text-muted">
            Sur un poste partagé, rien n'est écrit durablement&nbsp;: la copie locale est vidée à la
            fermeture de l'onglet.
          </p>

          <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-line pt-3 text-xs text-muted">
            <span className="min-w-0 flex-1">
              Copie locale&nbsp;: <span className="font-bold text-ink">{offline.count}</span> élément
              {offline.count > 1 ? "s" : ""} · {formatSize(offline.bytes)}
              {offline.pending ? (
                <>
                  {" "}
                  · <span className="font-bold text-ink">{offline.pending}</span> action
                  {offline.pending > 1 ? "s" : ""} en attente
                </>
              ) : null}
            </span>
            <button
              type="button"
              onClick={empty}
              disabled={purging || (!offline.count && !offline.pending)}
              className="flex-none rounded-full border border-border-nav px-3 py-1.5 font-bold text-ink transition hover:border-forest hover:text-forest disabled:opacity-40"
            >
              {purging ? "Suppression…" : "Vider le cache"}
            </button>
          </div>
        </div>
      ) : null}
    </section>
  );
}

/**
 * Raccourcis clavier et confort de lecture (T19). Les raccourcis sur lettre
 * seule sont **actifs par défaut** mais peuvent être coupés (WCAG 2.2 SC 2.1.4) ;
 * la densité règle l'espacement des listes. Le respect du mouvement réduit est
 * automatique (préférence système), l'aide est consultable ici comme via « ? ».
 */
function AccessibilitySection() {
  const { prefs, setPref } = useMail();
  const [helpOpen, setHelpOpen] = useState(false);
  const enabled = prefs.shortcuts !== false;

  return (
    <section className="mt-6">
      <h3 className="pierre-eyebrow">Raccourcis et accessibilité</h3>
      <p className="mt-1 text-xs text-muted">
        Des raccourcis clavier façon Gmail pour agir sans la souris. Ils s’effacent pendant la
        saisie dans un champ et se coupent ici si tu préfères.
      </p>

      <label className="mt-3 flex cursor-pointer items-center gap-2.5 rounded-input px-2 py-2 text-sm text-ink transition hover:bg-white">
        <input
          type="checkbox"
          checked={enabled}
          onChange={(event) => setPref("shortcuts", event.target.checked)}
          className="h-4 w-4 accent-[#568B47]"
        />
        <span className="min-w-0 flex-1">Activer les raccourcis clavier</span>
      </label>

      <fieldset className="mt-3 flex flex-col gap-1">
        <legend className="px-2 text-[11px] font-bold text-muted">Densité des listes</legend>
        {DENSITY_OPTIONS.map((option) => (
          <label
            key={option.value}
            className="flex cursor-pointer items-center gap-2.5 rounded-input px-2 py-2 text-sm text-ink transition hover:bg-white"
          >
            <input
              type="radio"
              name="density"
              value={option.value}
              checked={(prefs.density || "comfort") === option.value}
              onChange={() => setPref("density", option.value)}
              className="h-4 w-4 accent-[#568B47]"
            />
            {option.label}
          </label>
        ))}
      </fieldset>

      <button
        type="button"
        onClick={() => setHelpOpen(true)}
        className="mt-3 flex items-center gap-1.5 rounded-full border border-border-nav px-3 py-1.5 text-xs font-bold text-ink transition hover:border-forest hover:text-forest"
      >
        <Icon.Text size={15} /> Afficher l’aide des raccourcis
      </button>
      <p className="mt-2 text-[11px] text-muted">
        Le mouvement réduit suit le réglage de ton système&nbsp;: les animations se coupent
        automatiquement.
      </p>

      {helpOpen ? <ShortcutsHelp onClose={() => setHelpOpen(false)} /> : null}
    </section>
  );
}

/**
 * Notifications bureau (T20). **Opt-in** : rien ne s'affiche tant que
 * l'interrupteur n'est pas activé *et* que le navigateur a accordé son
 * autorisation (`Notification.requestPermission()`). Stalwart n'expose pas
 * d'abonnement push VAPID : l'alerte s'appuie sur la synchronisation déjà en
 * place (flux SSE et sondage de secours), donc navigateur ouvert.
 */
function NotificationsSection() {
  const { prefs, setPref } = useMail();
  const [supported] = useState(() => typeof Notification !== "undefined");
  const [permission, setPermission] = useState(() =>
    typeof Notification === "undefined" ? "denied" : Notification.permission
  );
  const enabled = Boolean(prefs.notifications);

  const toggle = async (next) => {
    if (!next) {
      setPref("notifications", false);
      return;
    }
    if (!supported) return;
    let state = Notification.permission;
    if (state === "default") state = await Notification.requestPermission();
    setPermission(state);
    setPref("notifications", state === "granted");
  };

  return (
    <section className="mt-6">
      <h3 className="pierre-eyebrow">Notifications bureau</h3>
      <p className="mt-1 text-xs text-muted">
        Préviens-moi à l’arrivée de nouveaux messages, même quand l’onglet n’est pas au premier
        plan. Le navigateur demande son autorisation à l’activation.
      </p>

      <label className="mt-3 flex cursor-pointer items-center gap-2.5 rounded-input px-2 py-2 text-sm text-ink transition hover:bg-white">
        <input
          type="checkbox"
          checked={enabled && permission === "granted"}
          disabled={!supported || permission === "denied"}
          onChange={(event) => toggle(event.target.checked)}
          className="h-4 w-4 accent-[#568B47] disabled:opacity-40"
        />
        <span className="min-w-0 flex-1">Afficher une notification de nouveau message</span>
      </label>

      {!supported ? (
        <p className="mt-1 pl-6 text-[11px] text-muted">
          Ce navigateur ne prend pas en charge les notifications.
        </p>
      ) : permission === "denied" ? (
        <p className="mt-1 pl-6 text-[11px] text-muted">
          Les notifications sont bloquées pour ce site&nbsp;: autorise-les dans les réglages du
          navigateur puis reviens ici.
        </p>
      ) : (
        <p className="mt-1 pl-6 text-[11px] text-muted">
          L’alerte suit la synchronisation du webmail&nbsp;: l’onglet doit rester ouvert.
        </p>
      )}
    </section>
  );
}

/**
 * Fenêtre de réglages (T16) : préférences **personnelles** d'affichage (tri de
 * la liste, stockées localement par utilisateur), **identités** par adresse
 * (nom, couleur, signature — persistées côté serveur) et **répondeur d'absence**
 * par adresse (T17, singleton `VacationResponse`).
 */
export default function PreferencesDialog({ onClose }) {
  const { accounts, prefs, setPref, updateAccount, uploadSignaturePhoto, removeSignaturePhoto } =
    useMail();
  const ref = useRef(null);
  useFocusScope(true, ref, onClose, { trap: true, initial: '[data-prefs-close]' });

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-ink/40 p-4">
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-label="Réglages"
        className="my-8 w-full max-w-lg rounded-card border border-line bg-cream shadow-card"
      >
        <header className="flex items-center gap-2 border-b border-line bg-white px-5 py-3">
          <Icon.Settings size={17} className="text-muted" />
          <h2 className="min-w-0 flex-1 text-base font-extrabold tracking-[-0.02em] text-ink">
            Réglages
          </h2>
          <button
            type="button"
            data-prefs-close
            onClick={onClose}
            aria-label="Fermer les réglages"
            className="flex h-8 w-8 flex-none items-center justify-center rounded-full text-muted transition hover:bg-cream hover:text-ink"
          >
            <Icon.Close size={16} />
          </button>
        </header>

        <div className="scroll-thin max-h-[75vh] overflow-y-auto px-5 py-4">
          <section>
            <h3 className="pierre-eyebrow">Affichage</h3>
            <p className="mt-1 text-xs text-muted">
              Ces préférences sont personnelles&nbsp;: elles suivent ton compte sur ce poste.
            </p>
            <fieldset className="mt-3 flex flex-col gap-1">
              <legend className="sr-only">Tri de la liste des conversations</legend>
              {SORT_OPTIONS.map((option) => (
                <label
                  key={option.value}
                  className="flex cursor-pointer items-center gap-2.5 rounded-input px-2 py-2 text-sm text-ink transition hover:bg-white"
                >
                  <input
                    type="radio"
                    name="sort"
                    value={option.value}
                    checked={prefs.sort === option.value}
                    onChange={() => setPref("sort", option.value)}
                    className="h-4 w-4 accent-[#568B47]"
                  />
                  {option.label}
                </label>
              ))}
            </fieldset>
          </section>

          <section className="mt-6">
            <h3 className="pierre-eyebrow">Adresses</h3>
            <p className="mt-1 text-xs text-muted">
              Nom affiché, couleur et signature de chaque adresse, pris en compte dans toute
              l’application (vue unifiée comprise). Chaque adresse est indépendante.
            </p>
            <div className="mt-3 flex flex-col gap-3">
              {accounts.length ? (
                accounts.map((account) => (
                  <AddressForm
                    key={account.id}
                    account={account}
                    onSave={updateAccount}
                    onUploadPhoto={uploadSignaturePhoto}
                    onRemovePhoto={removeSignaturePhoto}
                  />
                ))
              ) : (
                <p className="text-xs text-muted">Aucune adresse rattachée à cette organisation.</p>
              )}
            </div>
          </section>

          <section className="mt-6">
            <h3 className="pierre-eyebrow">Répondeur d’absence</h3>
            <p className="mt-1 text-xs text-muted">
              Réponse automatique envoyée pendant une absence, propre à chaque adresse. Les dates
              bornent la période&nbsp;; laissées vides, la réponse court jusqu’à sa désactivation.
            </p>
            <div className="mt-3 flex flex-col gap-3">
              {accounts.length ? (
                accounts.map((account) => (
                  <VacationForm key={account.id} account={account} />
                ))
              ) : (
                <p className="text-xs text-muted">Aucune adresse rattachée à cette organisation.</p>
              )}
            </div>
          </section>

          <TemplatesSection />

          <OfflineSection />

          <NotificationsSection />

          <AccessibilitySection />
        </div>
      </div>
    </div>
  );
}
