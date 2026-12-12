"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

export function Nav() {
  const onMetrics = usePathname() === "/metrics";
  const links = [
    { href: "/", label: "Incidents", active: !onMetrics },
    { href: "/metrics", label: "Metrics", active: onMetrics },
  ];

  return (
    <header className="border-b border-line bg-surface">
      <nav className="mx-auto flex max-w-5xl items-center gap-6 px-5 py-3">
        <Link href="/" className="font-semibold">
          IncidentOps
        </Link>
        {links.map(({ href, label, active }) => (
          <Link
            key={href}
            href={href}
            aria-current={active ? "true" : undefined}
            className={`text-sm hover:text-ink ${active ? "font-medium text-ink" : "text-muted"}`}
          >
            {label}
          </Link>
        ))}
      </nav>
    </header>
  );
}
