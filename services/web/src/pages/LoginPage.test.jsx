import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

const { auth } = vi.hoisted(() => ({
  auth: { user: null, ready: true, login: vi.fn() },
}));

vi.mock("../auth/AuthProvider.jsx", () => ({ useAuth: () => auth }));

import LoginPage, { safeInternalPath } from "./LoginPage.jsx";

/**
 * Régression n°7 : après connexion, on doit retrouver la **destination interne**
 * demandée (ex. `/dashboard`) et non retomber systématiquement sur la messagerie.
 */
function renderLogin(entry) {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/connexion" element={<LoginPage />} />
        <Route path="/dashboard" element={<p>tableau-de-bord</p>} />
        <Route path="/messagerie" element={<p>boite-de-reception</p>} />
      </Routes>
    </MemoryRouter>
  );
}

async function submit() {
  fireEvent.change(screen.getByPlaceholderText("direction@hotel-a.localhost"), {
    target: { value: "admin@pierre-ai.fr" },
  });
  fireEvent.change(screen.getByPlaceholderText("••••••••"), {
    target: { value: "admin1234" },
  });
  fireEvent.click(screen.getByRole("button", { name: /se connecter/i }));
}

describe("LoginPage — destination après connexion", () => {
  it("restaure la destination interne mémorisée (/dashboard)", async () => {
    auth.user = null;
    auth.login = vi.fn().mockResolvedValue({});
    renderLogin({ pathname: "/connexion", state: { from: "/dashboard" } });

    await submit();

    expect(await screen.findByText("tableau-de-bord")).toBeTruthy();
  });

  it("replie sur la messagerie quand la destination n'est pas un chemin interne", async () => {
    auth.user = null;
    auth.login = vi.fn().mockResolvedValue({});
    renderLogin({ pathname: "/connexion", state: { from: "//evil.example" } });

    await submit();

    expect(await screen.findByText("boite-de-reception")).toBeTruthy();
  });

  it("n'accepte qu'un chemin interne (jamais protocol-relative ni absolu externe)", () => {
    expect(safeInternalPath("/dashboard")).toBe("/dashboard");
    expect(safeInternalPath("/messagerie/2")).toBe("/messagerie/2");
    expect(safeInternalPath("//evil.example")).toBeNull();
    expect(safeInternalPath("https://evil.example")).toBeNull();
    expect(safeInternalPath(undefined)).toBeNull();
  });
});
