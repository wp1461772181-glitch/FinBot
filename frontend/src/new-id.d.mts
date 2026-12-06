export function newId(source?: Pick<Crypto, "getRandomValues"> & { randomUUID?: () => string }): string;
export function httpsAddress(location: Pick<Location, "protocol" | "hostname" | "host" | "pathname" | "search" | "hash">): string | null;
