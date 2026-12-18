"""The Excel file: which columns, and how the sheet looks."""
from io import BytesIO

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import phones


def _local(moment):
    return timezone.localtime(moment).replace(tzinfo=None, second=0, microsecond=0) if moment else None


COLUMNS = {
    # key: (heading, width, value)
    "name": ("Name", 24, lambda l: l.name),
    "mobile": ("Mobile", 18, lambda l: phones.pretty(l.mobile)),
    "email": ("Email", 28, lambda l: l.email),
    "town": ("Town", 18, lambda l: l.town),
    "kind": ("Type", 10, lambda l: l.get_kind_display()),
    "source": ("Source", 18, lambda l: l.get_source_display()),
    "ad_or_form": ("Ad or form", 32, lambda l: l.ad_or_form),
    "status": ("Status", 15, lambda l: l.get_status_display()),
    "follow_up_by": ("Follow-up by", 18, lambda l: l.assigned_to.name if l.assigned_to else ""),
    "follow_up_at": ("Next follow-up", 18, lambda l: _local(l.follow_up_at)),
    "received": ("Received", 18, lambda l: _local(l.received_at)),
    "answers": ("Form answers", 50, lambda l: "\n".join(f"{a.get('q', '')}: {a.get('a', '')}" for a in l.answers)),
}


HIDDEN = {"mobile": lambda l: phones.masked(l.mobile), "email": lambda l: phones.masked_email(l.email)}


def row(lead, columns, full=True):
    """full=False: the same hidden numbers as on the screen, also inside names and answers."""
    if full:
        return [COLUMNS[key][2](lead) for key in columns]
    values = [HIDDEN.get(key, COLUMNS[key][2])(lead) for key in columns]
    return [phones.mask_text(value) if isinstance(value, str) and key not in HIDDEN else value for key, value in zip(columns, values)]


def workbook(leads, columns, full=True):
    book = Workbook()
    sheet = book.active
    sheet.title = "Leads"
    sheet.append([COLUMNS[key][0] for key in columns])
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2A1F78")
        cell.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 22

    for number, lead in enumerate(leads, start=2):
        for column, value in enumerate(row(lead, columns, full), start=1):
            cell = sheet.cell(row=number, column=column)
            if isinstance(value, str):
                # Always plain text: a name typed as "=HYPERLINK(...)" must never run as a formula.
                cell.value = value
                cell.data_type = "s"
            else:
                cell.value = value
                if value is not None:
                    cell.number_format = "dd mmm yyyy, hh:mm AM/PM"
            cell.alignment = Alignment(vertical="top", wrap_text=columns[column - 1] == "answers")

    for position, key in enumerate(columns, start=1):
        sheet.column_dimensions[get_column_letter(position)].width = COLUMNS[key][1]
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    output = BytesIO()
    book.save(output)
    return output.getvalue()
