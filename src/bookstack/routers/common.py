from ..models import Loan
from ..schemas import LoanOut
from ..services import circulation


def loan_out(loan: Loan) -> LoanOut:
    fine = loan.fine_amount
    if circulation.is_overdue(loan):  # show what has accrued so far
        fine = circulation.fine_for(loan.due_at, circulation.utcnow())
    fields = {name: getattr(loan, name) for name in (
        "id", "user_id", "book_id", "status", "requested_at", "pickup_by", "issued_at", "due_at",
        "returned_at", "renewals", "fine_paid")}
    return LoanOut(**fields, book_title=loan.book.title, barcode=loan.copy.barcode,
                   fine_amount=fine, is_overdue=circulation.is_overdue(loan))
