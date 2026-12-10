import { Component } from "react";

import Button from "./Button.jsx";
import Icon from "./Icon.jsx";

/**
 * Protection contre les erreurs de **rendu** d'une page.
 *
 * Chaque brique est enveloppée séparément : une erreur de rendu dans une page
 * (messagerie, dashboard, administration) n'emporte ni la barre latérale du
 * Workspace (rendue par le cadre, en dehors de cette zone), ni les autres pages.
 * « Réessayer » réarme la protection et relance le rendu de la page.
 */
export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { failed: false };
    this.retry = this.retry.bind(this);
  }

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error, info) {
    // Trace technique : l'utilisateur, lui, ne voit que le message du cadre.
    console.error("Erreur de rendu d'une page du Workspace", error, info);
  }

  retry() {
    this.setState({ failed: false });
  }

  render() {
    if (!this.state.failed) return this.props.children;

    return (
      <div
        role="alert"
        className="flex h-full flex-col items-center justify-center gap-3 p-8 text-center"
      >
        <span className="flex h-11 w-11 items-center justify-center rounded-full bg-status-err-bg text-status-err">
          <Icon.Alert size={22} />
        </span>
        <h2 className="text-base font-extrabold tracking-[-0.02em] text-ink">
          Cette page n'a pas pu s'afficher
        </h2>
        <p className="max-w-sm text-sm text-muted">
          Le reste du Workspace reste accessible depuis le menu. Tu peux aussi
          relancer l'affichage de cette page.
        </p>
        <Button variant="ghost" onClick={this.retry} className="mt-1">
          <Icon.Refresh size={16} />
          Réessayer
        </Button>
      </div>
    );
  }
}
