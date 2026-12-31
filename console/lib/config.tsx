"use client";
import { createContext, useContext, type ReactNode } from "react";

/** Read from the environment when the server starts, so one built image works everywhere. */
export type Config = { appName: string; loginUrl: string; clientId: string; approvalsClientId: string; welcome: boolean; choosePassword: boolean; repoUrl: string };

const Ctx = createContext<Config | null>(null);

export function ConfigProvider({ value, children }: { value: Config; children: ReactNode }) {
  current = value;
  return <Ctx value={value}>{children}</Ctx>;
}

let current: Config | null = null;

export function useConfig(): Config {
  const c = useContext(Ctx);
  if (!c) throw new Error("no configuration");
  return c;
}

/** The same, for code outside components. */
export function config(): Config {
  if (!current) throw new Error("no configuration");
  return current;
}
