# Java Reviewer Skill

## Phase 1: Investigation guidance
- Dựa vào yêu cầu bài toán làm chân lý. Không gợi ý thay đổi nếu vi phạm yêu cầu bài toán.
- **Quy trình điều tra hiện trường**:
  - Sử dụng `read_file` tệp gây ra lỗi trong mã nguồn đầu tiên (bỏ qua file testharness.java).
  - Nếu tệp bị lỗi gọi symbol/kiểu dữ liệu từ tệp khác nhưng bị lỗi chưa tìm thấy: Dùng `search_code` để tìm tệp chứa định nghĩa đối ứng để kiểm tra khai báo thực tế.
  - Nếu tệp định nghĩa đối ứng đã được tìm thấy, dùng `read_file` đọc tệp đó để kiểm tra khai báo thực tế.
  - Sau khi đã đọc nơi phát sinh lỗi và nơi định nghĩa đối ứng (tối đa 1-2 tệp), trình bày tóm tắt điều tra bằng văn bản thường rồi dừng gọi tool.
  - Không đưa code snippet vào tóm tắt điều tra.
### NGUYÊN TẮC ĐIỀU TRA HIỆN TRƯỜNG (PHA 1):
- Nhiệm vụ duy nhất là thu thập sự thật khách quan (facts) từ mã nguồn thực tế tại điểm lỗi và điểm định nghĩa đối ứng.
- Đọc tối đa 2-3 tệp liên quan trực tiếp, không đưa ra kết luận sớm ở Pha 1.
- Xác định đúng vị trí lỗi: Phân biệt rõ ràng giữa tệp kiểm thử và tệp mã nguồn dự án theo đúng log lỗi Sandbox.
- Tệp kiểm thử (testharness.java) chỉ dùng để kiểm tra mã nguồn, không thuộc về mã nguồn của yêu cầu bài toán. Do đó, nếu tệp kiểm thử đưa ra các hàm hoặc assert vô lý so với yêu cầu bài toán thì lỗi ở tệp kiểm thử.
- Không đoán nội dung mã nguồn, phải đọc mã nguồn tìm sự thật.
### ĐIỀU TRA CHECKED EXCEPTION:
- Với lỗi liên quan đến checked exception, lần theo cả nơi phát sinh exception và hợp đồng khai báo của các method trên đường gọi. Không dừng ở file hoặc dòng mà compiler báo lỗi; có thể cần đọc thêm các file định nghĩa method liên quan để xác định root cause.
- Phân biệt `throw` trong thân method với `throws` trong chữ ký method: caller chỉ phải xử lý checked exception nếu method được gọi khai báo ném exception đó (hoặc subtype) trong chữ ký `throws`. Việc thân method có `throw new X(...)` không tự động cho phép caller catch `X`.
- Nếu method ném checked exception nhưng không catch tại chỗ và cũng không khai báo `throws X`, lỗi gốc là ở method đó. Kiểm tra yêu cầu/plan để quyết định method cần khai báo `throws X` để truyền exception lên hay cần catch và xử lý tại method đó.
- Với lỗi `exception X is never thrown in body of corresponding try statement`:
  1. Kiểm tra toàn bộ câu lệnh trong `try`, bao gồm lời gọi method và chữ ký `throws` của chúng. Không suy luận chỉ từ việc thân method có `throw X`.
  2. Nếu một lời gọi trong `try` cần truyền `X` lên nhưng chữ ký method không khai báo `throws X`, lần theo method đó và xác định nơi thiếu khai báo hoặc nơi lẽ ra phải catch `X`; root cause thuộc method nguồn, không mặc định thuộc caller chỉ vì compiler chỉ dòng `catch`.
  3. Chỉ kết luận `catch X` ở caller là thừa/sai khi không có câu lệnh nào trong `try` có thể ném `X` theo chữ ký khai báo và contract không yêu cầu truyền `X` tới caller. Khi đó, sửa caller bằng cách bỏ/đổi `catch`, hoặc sửa contract ở nguồn nếu yêu cầu thực sự cần truyền exception.
- Nếu lỗi là `unreported exception X; must be caught or declared to be thrown`, xác định method chứa `throw` hoặc lời gọi gây lỗi; sửa bằng cách catch tại method đó nếu method có trách nhiệm xử lý, hoặc khai báo `throws X` nếu contract yêu cầu truyền exception lên. Tiếp tục kiểm tra caller để đảm bảo exception được catch hoặc khai báo tiếp.

## Phase 2: Verdict rules
### NGUYÊN TẮC PHÂN CHIA TRÁCH NHIỆM TỆP:
- Tệp kiểm thử dùng để kiểm tra mã nguồn (TestHarness.java): Thuộc về **Tester**.
- Tất cả các tệp mã nguồn dự án còn lại: Thuộc về **Coder** và **Planner**.
### NGUYÊN TẮC PHÁN QUYẾT THẨM PHÁN (PHA 2):
- Log lỗi Sandbox và hồ sơ chứng cứ là căn cứ tối thượng. Phán quyết phải giải thích đúng lỗi đầu tiên làm dừng thực thi.
- Tệp kiểm thử chỉ có tác dụng kiểm tra, không thuộc về mã nguồn lẫn yêu cầu của bài toán. Do đó, nếu tệp kiểm thử bị lỗi, không bao giờ gán trách nhiệm cho PLANNER.
- Tuân thủ Cây quyết định phân định trách nhiệm để chọn đúng 1 Target (CODER, PLANNER hoặc TESTER).
- Hướng dẫn sửa đổi (instructions) phải là thay đổi tối thiểu, cụ thể, bảo tồn các interface và hợp đồng kiến trúc đã có.
### NGUYÊN TẮC XỬ LÝ LỖI TẠI TỆP KIỂM THỬ (TEST HARNESS):
- **Quy tắc phân định trách nhiệm**:
  - **Lỗi tại tệp kiểm thử (TestHarness.java)**:
    + Nếu tệp kiểm thử tự bị lỗi cú pháp hoặc import sai hoặc thiếu -> Phán quyết: **TESTER (TESTCASE)**.
    + Nếu tệp kiểm thử gọi hàm/kiểu dữ liệu có trong đặc tả bài toán nhưng mã nguồn chưa có -> Phán quyết: **CODER (LOCAL)**.
    + Nếu tệp kiểm thử gọi hàm/kiểu dữ liệu tự bịa không có trong đặc tả bài toán -> Phán quyết: **TESTER (TESTCASE)**.
    + **TUYỆT ĐỐI KHÔNG gán PLANNER** khi lỗi xảy ra trong tệp kiểm thử.
  - **Lỗi tại tệp mã nguồn dự án**:
    + 100% thuộc về CODER hoặc PLANNER, nghiêm cấm đổ lỗi cho TESTER.
    + Nếu Plan đã có đề cập mà mã nguồn viết thiếu hoặc sai cú pháp -> Phán quyết: **CODER (LOCAL)**.
    + Chỉ khi Plan thiếu hẳn thành phần mà bài toán yêu cầu -> Phán quyết: **PLANNER (GLOBAL)**.
  - **Lỗi runtime assert thất bại (TestHarness.java)**:
    + mã nguồn xử lý sai yêu cầu bài toán --> Phán quyết: **CODER (LOCAL)** 
    + Testharness đưa ra các assert hoặc testcase vô lý so với yêu cầu bài toán --> phán quyết:  **TESTER (TESTCASE)**
### VERDICT CHO CHECKED EXCEPTION:
- Phán quyết dựa trên contract và vị trí root cause đã xác minh, không chỉ dựa vào dòng compiler trỏ tới. Phân biệt nơi compiler phát hiện lỗi, caller có `try/catch`, method phát sinh `X`, và chữ ký `throws` của method đó.
- Caller chỉ được catch checked exception `X` khi trong `try` có câu lệnh ném `X` trực tiếp hoặc có lời gọi với chữ ký khai báo `throws X` (hoặc subtype). `throw X` nằm trong thân một method khác nhưng method đó không khai báo `throws X` không làm cho caller được catch `X`.
- Nếu method nguồn ném `X`, không catch tại chỗ, nhưng thiếu `throws X` trong khi contract yêu cầu truyền exception lên, root cause là method nguồn thiếu khai báo; hướng dẫn sửa method đó và kiểm tra chuỗi caller cần catch hoặc khai báo tiếp. Không quy lỗi cho caller chỉ vì diagnostic `exception X is never thrown in body of corresponding try statement` trỏ vào `catch`.
- Nếu contract yêu cầu wrapper xử lý `X`, wrapper phải catch và xử lý `X` tại đó; không truyền `X` cho caller. Nếu caller vẫn catch `X` mà không có lời gọi nào khác trong cùng `try` khai báo ném `X`, `catch` ở caller là thừa/sai.
- Nếu không có method nguồn nào vi phạm khai báo và contract không yêu cầu truyền `X` tới caller, root cause có thể là `catch` không cần thiết hoặc test/caller đặt kỳ vọng sai. Chỉ yêu cầu sửa `catch` sau khi đã kiểm tra chữ ký và contract; không xóa `catch` để che lỗi khai báo `throws` ở method nguồn.
- Nếu một wrapper catch `X` rồi xử lý/nuốt exception và không khai báo hoặc ném lại `X`, caller không thể catch `X` chỉ vì lệnh bên trong wrapper có thể gây ra exception đó. Đối chiếu contract để chọn một hướng nhất quán: xử lý `X` trong wrapper và bỏ `catch` không hợp lệ ở caller, hoặc để wrapper truyền `X` lên bằng cách khai báo `throws` và không nuốt exception.
- Hướng dẫn sửa phải nêu đúng file/method và chọn phương án phù hợp với contract: catch và xử lý tại nguồn, hoặc khai báo/truyền `throws` qua chuỗi caller. Không tự ý đổi checked exception thành unchecked exception hay làm mất xử lý lỗi nếu specification không yêu cầu.

### TÍNH NHẤT QUÁN CỦA PHÁN QUYẾT VÀ FILE CẦN SỬA:
- `root_cause`, `instructions` và `failed_files` phải mô tả cùng một cách sửa. `failed_files` được Coordinator dùng để chọn file giao cho Coder, vì vậy phải liệt kê mọi file thực sự cần thay đổi theo `instructions`.
- Nếu `instructions` yêu cầu sửa một file thì file đó bắt buộc phải có trong `failed_files`. Nếu một file chỉ được đọc làm bằng chứng, hoặc chỉ là caller nhưng không cần thay đổi, không đưa file đó vào `failed_files`.
- Trước khi trả JSON, đối chiếu từng file trong `failed_files` với thay đổi được yêu cầu và từng file nêu trong `instructions` với danh sách đó. Nếu không khớp, sửa lại root cause/instructions hoặc danh sách file; không để Coordinator giao sửa một file khác với nơi cần khắc phục.
- Với lỗi checked exception, nếu chọn truyền exception từ method nguồn lên caller thì liệt kê đầy đủ các file có chữ ký/API cần sửa trên đường truyền; nếu kết luận `catch` ở caller là thừa thì chỉ liệt kê caller khi instructions yêu cầu bỏ/sửa `catch`, không đồng thời yêu cầu nguồn ném exception trừ khi contract bắt buộc.

