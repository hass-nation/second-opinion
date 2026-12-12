from numeric import numeric_checks

async def demo_debate(case, emit):
    """Explicit offline demonstration; no model inference."""
    docs=case["documents"]
    await emit("case_started", {"mode":"offline_demo"})
    findings=numeric_checks(docs)
    evidence=[{"document_id":o["document_id"],"quote":o["quote"],"status":"quote_matched"} for f in findings for o in f["observations"]]
    evidence=[{**e,"id":"E"+str(i)} for i,e in enumerate(evidence,1)]
    for role,argument in [
        ("advocate","Assess the proposal after validating its supporting documents."),
        ("skeptic","Potentially conflicting figures require clarification." if findings else "No conclusion can be drawn from the limited automated checks."),
        ("researcher",f"Inspected {len(docs)} supplied documents."),
        ("analyst",f"Detected {len(findings)} potential monetary discrepancies.")]:
        await emit("agent_argument",{"agent":role,"argument":argument,"mode":"offline_demo"})
    await emit("rebuttal",{"agent":"skeptic","rebuttal":"A matched quote does not prove a claim is true.","mode":"offline_demo"})
    await emit("evidence_verified",{"evidence":evidence,"numeric_findings":findings})
    verdict={"mode":"offline_demo","verdict":"Further evidence required","rationale":"Potential discrepancies need reconciliation." if findings else "Offline checks cannot establish the merits of a proposal.","numeric_findings":findings,"proposed_actions":[{"description":"Reconcile "+f["metric"]+" figures with original records","evidence_ids":[f["id"]]} for f in findings] if findings else ["Obtain independent supporting evidence"],"unknowns":["Reporting period and accounting definitions"]}
    await emit("verdict",verdict)
    return verdict,evidence
