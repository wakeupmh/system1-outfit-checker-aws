# `stylist/` — The System 2 Text-Only Agent

**In one sentence:** A Strands agent on Amazon Bedrock, running in a Lambda, that turns the decider's numeric verdict into friendly, 2–4 sentence fashion advice in Brazilian Portuguese — **without ever seeing the photo**.

## The Core Idea: Explainable & Private by Design

Because the System 1 decider already extracted the structured facts (`fit`, `margin`, `formality`, `palette`, `person`, `shoes`), the stylist never needs the image:

- **Privacy:** no faces or photos ever reach the LLM.
- **Cost:** ~500 text tokens in, ~100 out — a fraction of a cent a reply (`docs/unknowns.md`, B3).
- **No keys:** the Lambda's IAM role may call two Bedrock models and nothing else. There is no API key to store, leak or rotate.
- **Stage resilience:** if the first model hangs or is throttled, the stylist hands over to the next with the time that is left, and at `20 s` falls back to a deterministic pt-BR summary of the numbers (`fallback: true`) so the demo never stalls.

## File Map & Request Flow

```text
POST /style (Verdict or Choice JSON, text only)
   └─► describe() / describe_choice() (Portuguese labels + Look A/B/C + NONE_FIT_MAX < 25)
         └─► Nova 2 Lite  ──(timeout/error)──►  Nova Micro  ──(20 s)──►  fallback_advice()
```

- `app.py` — FastAPI app, Pydantic request validation (`Choice`, `Verdict`, `StyleRequest`), Portuguese prompt builders, the `Stylist` with remaining-deadline budgeting, `CannedLlm` (`STYLIST_MOCK=1`), and `handler`, the Lambda entry point (Mangum turns function URL events into requests).
- `requirements.txt` — What `infra/package-stylist.sh` puts in the Lambda zip.

## Design Notes

- **One attempt per model.** boto3 and Strands both retry a throttled call with backoff. Both are switched off, so a refusal reaches the next model at once.
- **A new agent per request.** A Strands `Agent` remembers its conversation, so a shared one would put one visitor's occasion in another's prompt. The Bedrock client is the part worth reusing, and it is.
- **CORS is the function URL's job.** If the app sent the headers too, the browser would see them twice and refuse the reply. `ALLOWED_ORIGINS` is for local runs only.
- **Inference profile ids, not model ids.** Nova 2 Lite has no in-region endpoint, so it is called as `us.amazon.nova-2-lite-v1:0` (`docs/unknowns.md`, B1).
- **No raw enum keys in prompts.** Given `smart_casual`, the model quoted it on screen, so `FORMALITY_PT` and `PALETTE_PT` translate the labels first.

## Try It Yourself

```bash
# Mock mode (no AWS account)
STYLIST_MOCK=1 uvicorn stylist.app:app --port 8081

# Real Bedrock, with your own AWS credentials
AWS_PROFILE=your-profile AWS_REGION=us-east-1 uvicorn stylist.app:app --port 8081

# The real agent in the Lambda runtime, against a stand-in for Bedrock (see dev/README.md)
python dev/lambda_check.py
```
