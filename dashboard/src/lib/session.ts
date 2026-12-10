// session.ts — token + project id storage. Token lives in sessionStorage (cleared with the tab, not shared across tabs);
// project id is not a secret so it stays in localStorage for convenience.
const TOKEN_KEY = "axiom_token";
const PROJECT_KEY = "axiom_project";

export const getToken = (): string | null => sessionStorage.getItem(TOKEN_KEY);
export const setToken = (t: string): void => sessionStorage.setItem(TOKEN_KEY, t);
export const clearToken = (): void => sessionStorage.removeItem(TOKEN_KEY);
export const getProject = (): string | null => localStorage.getItem(PROJECT_KEY);
export const setProject = (id: string): void => localStorage.setItem(PROJECT_KEY, id);
export const clearProject = (): void => localStorage.removeItem(PROJECT_KEY);
