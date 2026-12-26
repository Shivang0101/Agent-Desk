"use client";
import { use, useCallback, useEffect, useState } from "react";
import { Btn, Err } from "@/components/ui";
import type { Row } from "@/lib/api";

// The page a customer opens to pay. No sign-in, and no workspace details beyond who is asking and what for.
// Whatever happens in this browser, the server decides whether it was paid: it checks Razorpay's signature
// and then asks Razorpay.

const CHECKOUT = "https://checkout.razorpay.com/v1/checkout.js";

async function call(path: string, method = "GET", body?: unknown): Promise<Row> {
  const res = await fetch(path, { method, headers: body ? { "content-type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Something went wrong. Please try again.");
  return data;
}

function loadCheckout(): Promise<any> {
  return new Promise((resolve, reject) => {
    const w = window as any;
    if (w.Razorpay) return resolve(w.Razorpay);
    const s = document.createElement("script");
    s.src = CHECKOUT;
    s.onload = () => resolve(w.Razorpay);
    s.onerror = () => reject(new Error("The payment window could not be loaded. Please check your connection."));
    document.head.append(s);
  });
}

export default function Pay({ params }: { params: Promise<{ token: string }> }) {
  const { token } = use(params);
  const base = `/guard/pay/${encodeURIComponent(token)}`;
  const [view, setView] = useState<Row | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => call(base).then((v) => { setView(v); setError(null); }).catch((e) => setError(e.message)), [base]);
  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    if (view?.status !== "verifying") return;
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, [view?.status, load]);

  const pay = async () => {
    setBusy(true);
    setError(null);
    try {
      const o = await call(`${base}/start`, "POST");
      if (o.simulated) {
        await call(`${base}/simulate`, "POST");
        await load();
        return setBusy(false);
      }
      const Razorpay = await loadCheckout();
      const window_ = new Razorpay({
        key: o.key_id,
        order_id: o.order_id,
        amount: o.amount_minor,
        currency: o.currency,
        name: view?.seller,
        description: view?.description,
        handler: async (r: Row) => {
          try {
            await call(`${base}/confirm`, "POST", { razorpay_payment_id: r.razorpay_payment_id, razorpay_signature: r.razorpay_signature });
            await load();
          } catch (e) {
            await load(); // it may have gone through all the same
            setError((e as Error).message);
          }
          setBusy(false);
        },
        modal: { ondismiss: () => { setBusy(false); void load(); } },
      });
      window_.open();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  return (
    <main className="narrow">
      {view && (
        <section className="card">
          <p className="muted">{view.seller}</p>
          <h1>{view.description}</h1>
          <p className="big">{view.amount}</p>
          <p className="muted">For {view.customer}</p>
          {view.status === "open" && <Btn tone="primary" disabled={busy} onClick={pay}>{view.simulated ? "Pretend to pay" : "Pay"}</Btn>}
          {view.status === "verifying" && <p>Your payment is being confirmed. This page updates by itself.</p>}
          {view.status === "paid" && <p><b>Paid. Thank you.</b></p>}
          {view.status === "cancelled" && <p>This request was cancelled. Nothing is due.</p>}
          {view.test_mode && <p className="muted" style={{ marginTop: 14 }}>Test mode. No real money moves.</p>}
        </section>
      )}
      <Err error={error} />
    </main>
  );
}
