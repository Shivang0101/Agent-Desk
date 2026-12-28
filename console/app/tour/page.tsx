"use client";
import { useEffect } from "react";
import { startTour } from "@/lib/tour";

/** The address to put into a resume: it opens the sample company at once. */
export default function Tour() {
  useEffect(() => {
    startTour();
    location.replace("/");
  }, []);
  return <main className="game"><p>Opening the sample company.</p></main>;
}
