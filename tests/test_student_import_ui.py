from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select

from backend.app.models import ClassEnrollment, Student
from test_student_import import import_context as import_context
from test_web_ui import browser_page as browser_page


def serve_students(page, client):
    root = Path(__file__).resolve().parents[1] / "frontend"
    uploads = []

    def handle(route):
        request = route.request
        url = urlsplit(request.url)
        if url.path in {"/demo/students", "/demo/sessions", "/demo/attendance", "/demo/faces"}:
            route.fulfill(path=str(root / (url.path.split("/")[-1] + ".html")), content_type="text/html")
        elif url.path.startswith("/demo/assets/"):
            name = url.path.rsplit("/", 1)[1]
            route.fulfill(path=str(root / name), content_type="text/javascript" if name.endswith(".js") else "text/css")
        else:
            assert request.headers.get("authorization") == "Bearer test-token"
            headers = {"Content-Type": request.headers["content-type"]} if "content-type" in request.headers else {}
            response = client.request(request.method, url.path + ("?" + url.query if url.query else ""),
                                      content=request.post_data_buffer, headers=headers)
            if url.path == "/students/import":
                uploads.append(response.json())
            route.fulfill(status=response.status_code, body=response.content,
                          headers={key: value for key, value in response.headers.items() if key != "content-length"})

    page.route("http://localhost/**", handle)
    page.goto("http://localhost/demo/students")
    return uploads


def test_preview_import_and_class_change_use_real_api_without_writing_local_database(browser_page, import_context):
    page, expect = browser_page
    client, db, class_, _ = import_context
    uploads = serve_students(page, client)
    page.locator("#openStudentImport").click()
    expect(page.locator("#studentImportDialog")).to_be_visible()
    expect(page.locator("#confirmStudentImport")).to_be_disabled()
    content = "MSSV,Họ và tên,Lớp\n00123,Nguyễn Văn An,KTPM\n00123,Duplicate,KTPM\nBAD,,KTPM\n".encode()
    page.locator("#studentImportFile").set_input_files({"name": "students.csv", "mimeType": "text/csv", "buffer": content})
    page.locator("#previewStudentImport").click()
    expect(page.locator("#studentImportSummary")).to_have_text("3 dòng · 1 hợp lệ · 1 trùng · 1 lỗi")
    expect(page.locator("#confirmStudentImport")).to_be_enabled()
    assert db.scalar(select(Student)) is None
    page.locator("#studentImportClass").select_option(str(class_.id))
    expect(page.locator("#confirmStudentImport")).to_be_disabled()
    expect(page.locator("#studentImportResults")).to_be_hidden()
    page.locator("#previewStudentImport").click()
    expect(page.locator("#confirmStudentImport")).to_be_enabled()
    page.locator("#confirmStudentImport").click()
    expect(page.locator("#studentImportSummary")).to_have_text("Đã thêm 1 sinh viên · 1 trùng đã bỏ qua · 1 dòng lỗi")
    expect(page.locator("#confirmStudentImport")).to_be_disabled()
    expect(page.locator("#studentCount")).to_have_text("1 / 1 sinh viên")
    assert db.scalar(select(Student)).student_code == "00123"
    assert db.scalar(select(ClassEnrollment)).class_id == class_.id
    assert sum(not result["dry_run"] for result in uploads) == 1
    page.locator("#closeStudentImport").click()
    expect(page.locator("#studentsTable")).to_contain_text("Nguyễn Văn An")


def test_excel_template_download_and_file_errors_stay_inside_dialog(browser_page, import_context, tmp_path):
    page, expect = browser_page
    client, *_ = import_context
    uploads = serve_students(page, client)
    page.locator("#openStudentImport").click()
    with page.expect_download() as download:
        page.locator('[data-student-template="xlsx"]').click()
    assert download.value.suggested_filename == "mau-sinh-vien.xlsx"
    path = tmp_path / "template.xlsx"
    download.value.save_as(path)
    page.locator("#studentImportFile").set_input_files({"name": "template.xlsx",
        "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "buffer": path.read_bytes()})
    page.locator("#previewStudentImport").click()
    expect(page.locator("#studentImportSummary")).to_have_text("1 dòng · 1 hợp lệ · 0 trùng · 0 lỗi")
    page.locator("#studentImportFile").set_input_files({"name": "bad.csv", "mimeType": "text/csv", "buffer": b"wrong,headers\nA,Name\n"})
    page.locator("#previewStudentImport").click()
    expect(page.locator("#studentImportNotice")).to_contain_text("Cần cột MSSV")
    expect(page.locator("#confirmStudentImport")).to_be_disabled()
    expect(page.locator("#studentImportResults")).to_be_hidden()
    assert all(result.get("dry_run", True) for result in uploads)


def test_course_roster_selection_and_session_navigation(browser_page, import_context):
    page, expect = browser_page
    client, db, first, _ = import_context
    a, b, c = [Student(student_code=f"SV{i}", full_name=name, class_label="D23")
               for i, name in enumerate(["An", "Bình", "Chi"], 1)]
    db.add_all([a, b, c])
    db.flush()
    db.add(ClassEnrollment(student_id=b.id, class_id=first.id))
    db.commit()
    serve_students(page, client)
    page.locator("#newClass").click()
    page.locator("#classCode").fill("XLA01")
    page.locator("#className").fill("Xử lý ảnh")
    page.locator("#classForm button[type=submit]").click()
    expect(page.locator("#rosterTitle")).to_contain_text("XLA01")
    expect(page.locator("#studentCount")).to_have_text("0 / 0 sinh viên")
    page.locator("#addMembers").click()
    page.locator("#memberChoices label").filter(has_text="SV1").click()
    page.locator("#memberSearch").fill("Bình")
    page.locator("#memberChoices label").click()
    expect(page.locator("#saveMembers")).to_have_text("Ghi danh (2)")
    page.locator("#saveMembers").click()
    expect(page.locator("#studentCount")).to_have_text("2 / 2 sinh viên")
    expect(page.locator("#studentsTable")).not_to_contain_text("SV3")
    course_id = page.locator("#rosterClass").input_value()
    page.locator("#openClassSession").click()
    expect(page.locator("#sessionClass")).to_have_value(course_id)
    page.locator("#sessionForm button[type=submit]").click()
    expect(page.locator("#sessionSubtitle")).to_contain_text("XLA01")
    expect(page.locator("#attendanceTable tr")).to_have_count(2)
    expect(page.locator("#attendanceTable")).not_to_contain_text("SV3")
    page.goto(f"http://localhost/demo/students?class_id={course_id}")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(f'[data-remove="{b.id}"]').click()
    expect(page.locator("#studentCount")).to_have_text("1 / 1 sinh viên")
    page.locator("#rosterClass").select_option(str(first.id))
    expect(page.locator("#studentsTable")).to_contain_text("SV2")
    page.locator("#rosterClass").select_option("none")
    expect(page.locator("#studentsTable")).to_contain_text("SV3")
    expect(page.locator("#studentCount")).to_have_text("1 / 1 sinh viên")
    assert db.get(Student, b.id).deleted_at is None


def test_select_across_search_create_class_and_manage_from_profile(browser_page, import_context):
    page, expect = browser_page
    client, db, course, _ = import_context
    a = Student(student_code="001", full_name="Trần An", consent_status="granted")
    b = Student(student_code="002", full_name="Bình")
    db.add_all([a, b])
    db.flush()
    db.add(ClassEnrollment(class_id=course.id, student_id=a.id))
    db.commit()
    serve_students(page, client)
    page.locator("#studentSearch").fill("tran")
    page.locator("#selectVisible").check()
    page.locator("#studentSearch").fill("binh")
    page.locator(f'[data-pick="{b.id}"]').check()
    page.locator("#assignSelected").click()
    page.locator("#targetClass").select_option(str(course.id))
    expect(page.locator("#memberChoices input:disabled")).to_have_count(1)
    expect(page.locator("#saveMembers")).to_have_text("Ghi danh (1)")
    page.locator("#saveMembers").click()
    expect(page.locator("#notice")).to_contain_text("Đã ghi danh 1")
    expect(page.locator("#studentSearch")).to_have_value("binh")
    page.locator("#studentSearch").fill("")
    page.locator("#selectVisible").check()
    page.locator("#assignSelected").click()
    page.locator("#createForSelection").click()
    page.locator("#classCode").fill("ML01")
    page.locator("#className").fill("Học máy")
    page.locator("#classForm button[type=submit]").click()
    expect(page.locator("#saveMembers")).to_have_text("Ghi danh (2)")
    page.locator("#saveMembers").click()
    expect(page.locator("#notice")).to_contain_text("Đã ghi danh 2")
    page.locator("#showCourses").click()
    page.locator("#courseSearch").fill("hoc may")
    expect(page.locator(".course-row")).to_have_count(1)
    expect(page.locator(".course-name")).to_contain_text("2 sinh viên")
    page.locator(".course-name").click()
    page.locator(f'[data-edit="{b.id}"]').click()
    expect(page.locator("#currentCourses button")).to_have_count(2)
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(f'[data-drop="{course.id}"]').click()
    expect(page.locator("#currentCourses button")).to_have_count(1)
    page.locator("#resetStudent").click()
    expect(page.locator("#studentCount")).to_have_text("2 / 2 sinh viên")
    page.locator("#studentSearch").fill("tran")
    page.locator("#studentsTable a").click()
    expect(page.locator("#faceStudent")).to_have_value(str(a.id))
    expect(page.locator("#backToRoster")).to_contain_text("ML01")
    page.locator("#backToRoster").click()
    expect(page.locator("#studentSearch")).to_have_value("tran")
    expect(page.locator("#rosterTitle")).to_contain_text("ML01")
    page.locator("#openClassSession").click()
    expect(page.locator("#sessionSize")).to_contain_text("2 sinh viên")


def test_existing_import_is_opt_in_and_requires_preview(browser_page, import_context):
    page, expect = browser_page
    client, db, course, _ = import_context
    db.add(Student(student_code="001", full_name="Đã có", consent_status="revoked"))
    db.commit()
    serve_students(page, client)
    page.locator("#showCourses").click()
    page.locator("[data-add-course]").click()
    expect(page.locator("#memberChoices")).to_contain_text("Đã có")
    page.keyboard.press("Escape")
    page.locator("#openStudentImport").click()
    expect(page.locator("#studentImportClass")).to_have_value(str(course.id))
    page.locator("#studentImportFile").set_input_files(
        {"name": "roster.csv", "mimeType": "text/csv", "buffer": b"MSSV\n001\n"})
    page.locator("#importExisting").check()
    page.locator("#previewStudentImport").click()
    expect(page.locator("#studentImportSummary")).to_contain_text("1 hồ sơ có sẵn")
    expect(page.locator("#studentImportRows")).to_contain_text("Đã có")
    page.locator("#importExisting").uncheck()
    expect(page.locator("#confirmStudentImport")).to_be_disabled()
    page.locator("#importExisting").check()
    page.locator("#previewStudentImport").click()
    page.locator("#confirmStudentImport").click()
    expect(page.locator("#studentImportRows")).to_contain_text("Đã ghi danh")
    page.locator("#closeStudentImport").click()
    expect(page.locator("#studentsTable")).to_contain_text("Đã có")
    assert db.scalar(select(Student)).consent_status == "revoked"
