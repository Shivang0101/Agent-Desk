"use client";
import NextLink, { useLinkStatus } from "next/link";
import { useRouter } from "next/navigation";
import type { ComponentProps } from "react";

/** A link that loads its page when someone points at it, not as soon as it is on the screen: a menu of thirteen links would
 * fetch thirteen pages, which a slow phone line pays for. While the page is on its way it says so. */
export default function Link({ children, ...rest }: ComponentProps<typeof NextLink>) {
  const router = useRouter();
  const early = () => router.prefetch(String(rest.href));
  return <NextLink prefetch={false} onMouseEnter={early} onFocus={early} onTouchStart={early} {...rest}>{children}<Coming /></NextLink>;
}

function Coming() {
  const { pending } = useLinkStatus();
  return pending ? <span className="coming" role="status" aria-label="Loading" /> : null;
}
