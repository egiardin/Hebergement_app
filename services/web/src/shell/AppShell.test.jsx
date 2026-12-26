import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";

import { AuthProvider } from "../auth/AuthProvider.jsx";
import AppShell from "./AppShell.jsx";

/**
 * Régression n°1 : le **brouillon** de la messagerie (état local porté par le
 * module monté sous l'`Outlet`) doit survivre au changement de **dossier**.
 *
 * On prouve le comportement à la racine : chaque sonde affiche son **rang de
 * montage**. Un remontage (régression d'origine : clé d'`ErrorBoundary` sur le
 * chemin complet de l'URL) incrémente le rang.
 */
const mounts = { mail: 0, dashboard: 0 };

function MailProbe() {
  const [ordinal] = useState(() => (mounts.mail += 1));
  const navigate = useNavigate();
  return (
    <div>
      <p>{`messagerie-montee:${ordinal}`}</p>
      <button type="button" onClick={() => navigate("/messagerie/2")}>
        dossier-2
      </button>
    </div>
  );
}

function DashboardProbe() {
  const [ordinal] = useState(() => (mounts.dashboard += 1));
  return <p>{`dashboard-montee:${ordinal}`}</p>;
}

function Boom() {
  throw new Error("panne de rendu simulée");
}

function renderShell(initial, dashboard = <DashboardProbe />) {
  return render(
    <AuthProvider>
      <MemoryRouter initialEntries={[initial]}>
        <Routes>
          <Route element={<AppShell />}>
            <Route path="/messagerie/:mailboxId?/:folderId?" element={<MailProbe />} />
            <Route path="/dashboard" element={dashboard} />
          </Route>
        </Routes>
      </MemoryRouter>
    </AuthProvider>
  );
}

beforeEach(() => {
  mounts.mail = 0;
  mounts.dashboard = 0;
});

afterEach(() => {
  cleanup();
});

describe("AppShell — préservation du module dans son périmètre", () => {
  it("change de dossier sans remonter le module (le brouillon survit)", () => {
    renderShell("/messagerie/1");
    expect(screen.getByText("messagerie-montee:1")).toBeTruthy();

    fireEvent.click(screen.getByText("dossier-2"));

    // Toujours un seul montage : l'`Outlet` n'a pas été remonté au changement de dossier.
    expect(screen.getByText("messagerie-montee:1")).toBeTruthy();
    expect(mounts.mail).toBe(1);
  });

  it("change de module et remonte bien le contenu (étanchéité entre briques)", () => {
    renderShell("/messagerie/1");
    fireEvent.click(screen.getByRole("link", { name: "Tableau de bord" }));

    expect(screen.getByText("dashboard-montee:1")).toBeTruthy();
    expect(screen.queryByText("messagerie-montee:1")).toBeNull();
  });

  it("isole la panne d'un module et réarme la protection au module suivant", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    renderShell("/messagerie/1", <Boom />);

    // On entre dans le module en panne : la protection affiche son message…
    fireEvent.click(screen.getByRole("link", { name: "Tableau de bord" }));
    expect(screen.getByText("Cette page n'a pas pu s'afficher")).toBeTruthy();
    // …sans emporter la barre latérale, qui reste accessible.
    expect(screen.getByRole("link", { name: "Messagerie" })).toBeTruthy();

    // Retour dans l'autre module : la protection est réarmée, le contenu se rend.
    fireEvent.click(screen.getByRole("link", { name: "Messagerie" }));
    expect(screen.getByText("messagerie-montee:2")).toBeTruthy();
    spy.mockRestore();
  });
});
