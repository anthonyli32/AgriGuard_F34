# Edits to existing files (requires the pick module to be integrated first)

## backend/app.py
1. Imports:
    from agriguard.vision.adapter import NullDetector as VisionNullDetector, make_detector
    from agriguard.vision.routes import register_vision
2. Signature:  def create_app(link, store, camera, detector=None, vision_detector=None):
   First line of the body:  vision_detector = vision_detector or VisionNullDetector()
3. In the /api/status route, change the detector line to:
    d["detector_available"] = bool(vision_detector.available)
4. Replace the existing  register_pick(app, link, guarded, store.root)  line with:
    detect_svc = register_vision(app, store, guarded, store.root, vision_detector)
    register_pick(app, link, guarded, store.root, detect_svc=detect_svc)
   and add next to the other static route:
    @app.route("/static/detect_panel.js")
    def detect_panel_js():
        return send_from_directory(os.path.join(HERE, "static"), "detect_panel.js")
5. In the __main__ block:  app = create_app(link, store, make_camera(), vision_detector=make_detector())
   (make_detector raises ValueError with a clear message if the env vars are inconsistent; let it fail at startup.)

## backend/agriguard/pick/routes.py
Replace with the file in this kit (diff first; it only adds detection support and one early check in /api/pick/step).

## backend/static/index.html
Add before </body>, after the existing script tags:   <script src="/static/detect_panel.js"></script>
