"""Model execution, evaluation and generated capability checks."""
import json

from .. import config, db, labels


def register(add):
    add("check-models", check_models, "exercise configured endpoints on generated images and synthetic Ask", store=False)
    add("check-context", check_context, "measure generated Ask prompts on a local llama.cpp server", store=False)
    add("check-documents", check_documents, "test vision on generated travel and receipt cards", store=False)
    add("evaluate-text", evaluate_text, "compare multilingual retrieval on sample phrases and stored dish readings")
    add("index-text", index_text, "index current dish names and captions for local cross-language retrieval")
    add("embed", embed, "compute DINOv3 embeddings for imported photos")
    cls = add("classify", classify, "classify photos missing this checkpoint. Check standalone_pending in crumbs status first")
    cls.add_argument("--workers", type=int, default=4)
    selected = add("classify-photos", classify_photos, "classify selected photos with missing or recovered labels")
    selected.add_argument("photos", metavar="ID", nargs="+", help="individual photo IDs only")
    labeled = add("classify-labeled", classify,
                  "evaluate the decision model on owner-labeled photos. Check comparison_pending in crumbs status first")
    labeled.add_argument("--workers", type=int, default=4)
    labeled.add_argument("--cue", choices=labels.EVIDENCE,
                         help="send only photos with a yes or no answer to this cue instead of category labels")
    ext = add("extract", extract, "read eligible photos missing this checkpoint. Check standalone_pending in crumbs status first")
    ext.add_argument("--workers", type=int, default=4)
    photos = add("read-photos", read_photos, "read selected photos with no active extraction, including skipped photos")
    photos.add_argument("photos", metavar="ID", nargs="+", help="individual photo IDs only")
    verify = add("verify-extractions", verify_extractions, "check active photo readings against the current schema offline")
    verify.add_argument("--reread", action="store_true", help="send only invalid readings' photos to the vision model")
    desc = add("describe", describe, "caption selected photos and infer subject cues using the vision endpoint")
    desc.add_argument("photos", metavar="ID", nargs="+", help="one or more photo IDs or 'all' for the entire store")
    desc.add_argument("--workers", type=int, default=2)
    docs = add("read-documents", read_documents, "send selected photos to the vision model for private document readings")
    docs.add_argument("photos", metavar="ID", nargs="+", help="individual photo IDs only")
    docs.add_argument("--workers", type=int, default=2)
    add("score", score, "score model output against user labels")
    crops = add("compare-crops", compare_crops, "call vision on labeled photos, center crops and region crops", store=False)
    crops.add_argument("--synthetic", action="store_true", help="use only generated images without opening a store")
    models = add("compare-models", compare_models, "compare stored decisions on shared owner labels, offline")
    regions = add("evaluate-regions", evaluate_regions, "estimate extra extraction reads from saved boxes, offline")
    images = add("evaluate-image-search", evaluate_images, "test fixed visual queries on labeled photos, offline")
    images.add_argument("directory", help="trusted local CLIP ViT-L/14 checkpoint (224 px, safetensors)")
    for report in (models, regions, images):
        report.add_argument("files", nargs="*", metavar="NAME=FILE", help="optional saved classification JSONL")


def index_text(conn, args):
    from ..text_index import build

    print(json.dumps(build(conn), indent=2))


def evaluate_text(conn, args):
    from ..text_eval import evaluate

    print(json.dumps(evaluate(conn), indent=2))


def _batch(conn, args, role, reader, **kwargs):
    from .. import model_batch, model_endpoints

    model = model_endpoints.endpoint(role).storage_model
    try:
        stats = model_batch.record(conn, args.cmd, model, reader, workers=args.workers, **kwargs)
    except model_batch.Incomplete as error:
        stats = error.stats
    print(json.dumps(stats, indent=2))
    return int(bool(stats["failed"] or stats["unattempted"]))


def classify(conn, args):
    from ..classify import classify_all

    return _batch(conn, args, "decision", classify_all, labeled_only=args.cmd == "classify-labeled",
                  cue=getattr(args, "cue", None))


def classify_photos(conn, args):
    from ..classify import classify_selected

    report = classify_selected(conn, args.photos)
    print(json.dumps(report, indent=2))
    return int(bool(report["failed"] or report["unattempted"]))


def extract(conn, args):
    from ..extract import extract_all

    return _batch(conn, args, "vision", extract_all)


def read_photos(conn, args):
    from ..extract import read_selected

    report = read_selected(conn, args.photos)
    print(json.dumps(report, indent=2))
    return int(bool(report["failed"] or report["unattempted"]))


def verify_extractions(conn, args):
    from ..extract import verify

    report = verify(conn, reread=args.reread)
    print(json.dumps(report, indent=2))
    return int(report["remaining"] > 0)


def describe(conn, args):
    from ..descriptions import describe as caption

    result = caption(conn, args.photos, args.workers)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def read_documents(conn, args):
    from ..documents import read

    try:
        result = read(conn, args.photos, args.workers)
    except LookupError as exc:
        raise ValueError(str(exc)) from None
    print(json.dumps(result, ensure_ascii=False, indent=2))


def compare_models(conn, args):
    from ..score import compare_models as compare

    print(json.dumps(compare(conn, args.files), indent=2, ensure_ascii=False))


def evaluate_regions(conn, args):
    from ..region_eval import evaluate

    print(json.dumps(evaluate(conn, args.files), indent=2, ensure_ascii=False))


def evaluate_images(conn, args):
    from ..image_eval import evaluate

    print(json.dumps(evaluate(conn, args.directory, args.files), indent=2))


def score(conn, args):
    from ..score import score_all

    print(json.dumps(score_all(conn), indent=2, ensure_ascii=False))


def embed(conn, args):
    from ..embed import embed_all

    print(json.dumps(embed_all(conn), indent=2))


def check_models(_conn, args):
    from ..model_check import check

    try:
        report = check()
    except Exception as e:
        # A provider exception can include a URL, request or response body.
        raise ValueError(f"Model check failed ({type(e).__name__}). Check endpoint settings and image tools.") from None
    print(json.dumps(report, indent=2))
    return int(not report["ready"])


def check_context(_conn, args):
    from ..context_check import check

    print(json.dumps(check(), indent=2))


def check_documents(_conn, args):
    from ..document_check import check as check_documents

    try:
        report = check_documents()
    except Exception as e:
        raise ValueError(f"Document check failed ({type(e).__name__}). Check vision settings and image tools.") from None
    print(json.dumps(report, indent=2))
    return int(not report["ready"])


def compare_crops(_conn, args):
    from contextlib import closing
    from ..crop_eval import compare, synthetic

    try:
        if args.synthetic:
            result = synthetic()
        else:
            with closing(db.connect(config.DB_PATH)) as conn:
                db.init_schema(conn)
                result = compare(conn)
    except Exception as e:
        raise ValueError(f"Crop comparison failed ({type(e).__name__}). Check vision settings and image tools.") from None
    print(json.dumps(result, indent=2))
    return int(result["failed"] > 0 or result["unavailable"] > 0)
