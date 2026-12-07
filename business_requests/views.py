from django.http import HttpResponseForbidden, HttpResponseNotAllowed, JsonResponse
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.shortcuts import get_object_or_404, redirect, render
from django.contrib import messages
from django.db import transaction
from django.utils import timezone
import csv
from django.http import HttpResponse

from organizations.models import (Country, Organization, OrganizationMember, OrganizationOnboardingMessage,)
from customers.models import Customer

from .models import (
    Department,
    DepartmentMember,
    BusinessRequest,
    RequestAssignment,
    WorkflowStep,
    StaffContact,
)
from django.contrib.auth import login
from django.core.mail import send_mail
from django.utils import timezone
from decimal import Decimal, InvalidOperation
from django.core.exceptions import ValidationError
from whatsapp.models import Conversation, Message, WhatsAppPhoneNumber, WhatsAppLocationRecord, WhatsAppLocationRecordHistory
from whatsapp.views import (
    send_whatsapp_message,
    send_whatsapp_template,
)
from django.conf import settings



from django.contrib.admin.views.decorators import staff_member_required


from .forms import CategoryQuestionsUploadForm
from .excel_importer import import_categories_from_excel



from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render

from business_requests.models import Department, DepartmentMember
from products.models import Product, ProductCategory, OrganizationCategoryAssignment
from organizations.utils import (
    get_user_organization,
    is_platform_administrator,
)


User = get_user_model()


@login_required
def platform_dashboard(request):
    """
    Platform dashboard for authorized Faltasi administrators.
    Includes master product category creation and assignment
    to organizations.
    """
    if not is_platform_administrator(request.user):
        return HttpResponseForbidden(
            "You are not authorized to access the platform dashboard."
        )

    if request.method == "POST":
        action = request.POST.get("action")

        # Assign a master category to an organization.
        if action == "assign_category":
            organization_id = request.POST.get("organization_id")
            category_id = request.POST.get("category_id")

            organization = Organization.objects.filter(
                pk=organization_id,
                status="active",
            ).first()

            category = ProductCategory.objects.filter(
                pk=category_id,
                organization__isnull=True,
            ).first()

            if not organization:
                messages.error(
                    request,
                    "Please select a valid active organization.",
                )

            elif not category:
                messages.error(
                    request,
                    "Please select a valid master category.",
                )

            else:
                assignment, created = (
                    OrganizationCategoryAssignment.objects.get_or_create(
                        organization=organization,
                        category=category,
                    )
                )

                if created:
                    messages.success(
                        request,
                        f"Category '{category.name}' assigned to "
                        f"'{organization.name}' successfully.",
                    )
                else:
                    messages.warning(
                        request,
                        "This category is already assigned to that "
                        "organization.",
                    )

            return redirect("business_requests:platform_dashboard")

        # Create a master product category.
        if action == "create_master_category":
            category_name = request.POST.get("name", "").strip()
            description = request.POST.get("description", "").strip()

            if not category_name:
                messages.error(
                    request,
                    "Category name is required.",
                )

            elif ProductCategory.objects.filter(
                organization__isnull=True,
                name__iexact=category_name,
            ).exists():
                messages.error(
                    request,
                    "This master category already exists.",
                )

            else:
                ProductCategory.objects.create(
                    organization=None,
                    name=category_name,
                    description=description,
                )

                messages.success(
                    request,
                    f"Master category '{category_name}' "
                    "created successfully.",
                )

            return redirect("business_requests:platform_dashboard")

    context = {
        "organization_count": Organization.objects.count(),
        "active_organization_count": Organization.objects.filter(
            status="active"
        ).count(),
        "organization_member_count": OrganizationMember.objects.filter(
            is_active=True
        ).values("user_id").distinct().count(),
        "customer_count": Customer.objects.count(),
        "request_count": BusinessRequest.objects.count(),
        "department_count": Department.objects.filter(
            is_active=True
        ).count(),

        # Master categories available for assignment.
        "master_categories": ProductCategory.objects.filter(
            organization__isnull=True
        ).order_by("name"),

        # Organizations available for category assignment.
        "organizations": Organization.objects.filter(
            status="active"
        ).order_by("name"),

        # Existing category assignments.
        "category_assignments": (
            OrganizationCategoryAssignment.objects.select_related(
                "organization",
                "category",
            ).order_by(
                "organization__name",
                "category__name",
            )
        ),
    }

    return render(
        request,
        "business_requests/platform_dashboard.html",
        context,
    )



@login_required
def switch_organization(request):
    """
    Allow platform administrators and ordinary organization
    members to switch between organizations they are authorized
    to access.
    """

    is_admin = is_platform_administrator(request.user)

    # 1. Get organizations available to the current user.
    if is_admin:
        organizations = Organization.objects.filter(
            status="active"
        ).order_by("name")

    else:
        organization_ids = OrganizationMember.objects.filter(
            user=request.user,
            is_active=True,
            organization__status="active",
        ).values_list("organization_id", flat=True)

        organizations = Organization.objects.filter(
            id__in=organization_ids,
            status="active",
        ).order_by("name")

    # 2. Ensure ordinary users have an active membership.
    if not is_admin and not organizations.exists():
        messages.error(
            request,
            "You have no active organization membership."
        )
        return redirect("business_requests:dashboard")

    # 3. Process organization selection.
    if request.method == "POST":
        organization_id = request.POST.get("organization_id")

        if not organization_id:
            messages.error(
                request,
                "Please select an organization."
            )
            return redirect(
                "business_requests:switch_organization"
            )

        organization = get_object_or_404(
            organizations,
            id=organization_id,
        )

        # Save the authorized selection in the session.
        request.session["active_organization_id"] = (
            organization.id
        )

        messages.success(
            request,
            f"Active organization changed to {organization.name}."
        )

        return redirect("business_requests:dashboard")

    # 4. Resolve the currently active organization.
    current_organization = get_user_organization(
        request.user,
        request=request,
    )

    # 5. Display the organization switcher.
    return render(
        request,
        "business_requests/switch_organization.html",
        {
            "organizations": organizations,
            "current_organization": current_organization,
        },
    )



@login_required
def business_dashboard(request):
    """
    Main dashboard for an organization.

    Platform administrators:
        Use the organization selected in the session.

    Normal organization users:
        Use their active organization membership.
    """

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        messages.error(
            request,
            "You are not assigned to an organization.",
        )
        return redirect("accounts:login")

    is_platform_admin = is_platform_administrator(request.user)

    active_organization_count = (
        OrganizationMember.objects
        .filter(
            user=request.user,
            is_active=True,
            organization__status="active",
        )
        .values("organization_id")
        .distinct()
        .count()
    )
    can_switch_organization = (
        is_platform_admin or active_organization_count > 1
    )



    current_membership = (
        OrganizationMember.objects
        .filter(
            user_id=request.user.id,
            organization_id=organization.id,
            is_active=True,
        )
        .select_related("user", "organization")
        .first()
    )

    department_membership = (
        DepartmentMember.objects
        .filter(
            user=request.user,
            department__organization=organization,
            is_active=True,
        )
        .select_related("department")
        .first()
    )

    customer_count = (
        Customer.objects
        .filter(
            organization=organization,
        )
        .count()
    )

    request_count = (
        BusinessRequest.objects
        .filter(
            customer__organization=organization,
        )
        .count()
    )

    staff_count = (
        OrganizationMember.objects
        .filter(
            organization=organization,
            is_active=True,
        )
        .values("user")
        .distinct()
        .count()
    )

    department_count = (
        Department.objects
        .filter(
            organization=organization,
            is_active=True,
        )
        .count()
    )

    context = {
        "organization": organization,
        "customer_count": customer_count,
        "request_count": request_count,
        "staff_count": staff_count,
        "department_count": department_count,
        "current_membership": current_membership,
        "department_membership": department_membership,
        "is_platform_admin": is_platform_admin,
        "can_switch_organization": can_switch_organization,
        "active_organization_count": active_organization_count,
    }

    return render(
        request,
        "business_requests/business_dashboard.html",
        context,
    )



@login_required
def gis_map(request):
    """
    GIS map canvas for the currently active organization.

    All active organization members can view locations.
    Only owners and admins can review or delete locations.
    """
    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        messages.error(
            request,
            "You are not assigned to an organization.",
        )
        return redirect("accounts:login")

    active_membership = OrganizationMember.objects.filter(
        organization=organization,
        user=request.user,
        is_active=True,
    ).first()

    is_platform_admin = is_platform_administrator(request.user)

    if not active_membership and not is_platform_admin:
        return HttpResponseForbidden(
            "You are not an active member of this organization."
        )

    can_manage_locations = bool(
        (active_membership and active_membership.is_active)
        or is_platform_admin
    )

    records = WhatsAppLocationRecord.objects.filter(
        organization=organization,
        is_deleted=False,
        location__isnull=False,
    )

    # Fetch all four map statistics with one database query.
    location_stats = records.aggregate(
        total=Count("pk"),
        pending=Count("pk", filter=Q(status="pending_review")),
        approved=Count("pk", filter=Q(status="approved")),
        rejected=Count("pk", filter=Q(status="rejected")),
    )

    context = {
        "organization": organization,
        "is_platform_admin": is_platform_admin,
        "can_manage_locations": can_manage_locations,
        "location_count": location_stats["total"],
        "pending_count": location_stats["pending"],
        "approved_count": location_stats["approved"],
        "rejected_count": location_stats["rejected"],
        "gis_data_url": "business_requests:gis_map_data",
    }

    return render(
        request,
        "business_requests/gis_map.html",
        context,
    )


@login_required
def gis_map_data(request):
    """
    Return GeoJSON locations belonging only to the active organization.

    Soft-deleted locations are excluded from normal map results.
    """
    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        return JsonResponse(
            {"error": "No active organization."},
            status=403,
        )

    active_membership = OrganizationMember.objects.filter(
        organization=organization,
        user=request.user,
        is_active=True,
    ).exists()

    if not active_membership and not is_platform_administrator(request.user):
        return JsonResponse(
            {"error": "You are not an active member of this organization."},
            status=403,
        )

    records = (
        WhatsAppLocationRecord.objects
        .filter(
            organization=organization,
            is_deleted=False,
            location__isnull=False,
        )
        # Load only columns used to build the map response.
        .only(
            "reference",
            "location",
            "subject_name",
            "subject_phone",
            "contact_person_name",
            "collector_name",
            "collector_phone",
            "location_name",
            "location_address",
            "location_description",
            "latitude",
            "longitude",
            "accuracy_meters",
            "source",
            "status",
            "collected_at",
            "created_at",
        )
        .order_by("-created_at")
    )

    # Optional status filter.
    status = request.GET.get("status", "").strip()

    valid_statuses = {
        value
        for value, label in WhatsAppLocationRecord.STATUS_CHOICES
    }

    if status:
        if status not in valid_statuses:
            return JsonResponse(
                {"error": "Invalid status filter."},
                status=400,
            )

        records = records.filter(status=status)

    # Optional text search.
    search = request.GET.get("q", "").strip()

    if search:
        records = records.filter(
            Q(subject_name__icontains=search)
            | Q(subject_phone__icontains=search)
            | Q(collector_name__icontains=search)
            | Q(collector_phone__icontains=search)
            | Q(location_name__icontains=search)
            | Q(location_address__icontains=search)
            | Q(location_description__icontains=search)
        )

    features = []

    for record in records.iterator():
        point = record.location

        features.append({
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [
                    point.x,
                    point.y,
                ],
            },
            "properties": {
                "reference": str(record.reference),
                "subject_name": record.subject_name,
                "subject_phone": record.subject_phone,
                "contact_person_name": record.contact_person_name,
                "collector_name": record.collector_name,
                "collector_phone": record.collector_phone,
                "location_name": record.location_name,
                "location_address": record.location_address,
                "location_description": record.location_description,
                "latitude": str(record.latitude),
                "longitude": str(record.longitude),
                "accuracy_meters": (
                    str(record.accuracy_meters)
                    if record.accuracy_meters is not None
                    else None
                ),
                "source": record.get_source_display(),
                "status": record.status,
                "status_label": record.get_status_display(),
                "collected_at": (
                    record.collected_at.isoformat()
                    if record.collected_at
                    else None
                ),
                "created_at": record.created_at.isoformat(),
            },
        })

    return JsonResponse({
        "type": "FeatureCollection",
        "features": features,
        "count": len(features),
    })


@login_required
def gis_create_location(request):
    """
    Create a location manually for the active organization.

    All active organization members may create locations.
    New records require review before approval.
    """

    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        return JsonResponse(
            {"success": False, "error": "No active organization."},
            status=403,
        )

    # Confirm the user is an active member of this organization.
    is_active_member = OrganizationMember.objects.filter(
        organization=organization,
        user=request.user,
        is_active=True,
    ).exists()

    if not is_active_member:
        return JsonResponse(
            {
                "success": False,
                "error": "You are not an active member of this organization.",
            },
            status=403,
        )

    subject_name = request.POST.get("subject_name", "").strip()
    subject_phone = request.POST.get("subject_phone", "").strip()
    contact_person_name = request.POST.get("contact_person_name", "").strip()
    location_name = request.POST.get("location_name", "").strip()
    location_address = request.POST.get("location_address", "").strip()
    location_description = request.POST.get(
        "location_description", ""
    ).strip()

    latitude_input = request.POST.get("latitude", "").strip()
    longitude_input = request.POST.get("longitude", "").strip()

    if not subject_name:
        return JsonResponse(
            {"success": False, "error": "Subject name is required."},
            status=400,
        )

    try:
        latitude = Decimal(latitude_input)
        longitude = Decimal(longitude_input)

    except (InvalidOperation, TypeError, ValueError):
        return JsonResponse(
            {
                "success": False,
                "error": "Enter valid latitude and longitude values.",
            },
            status=400,
        )

    record = WhatsAppLocationRecord(
        organization=organization,
        conversation=None,
        source_message=None,

        collector_name=(
            request.user.get_full_name()
            or request.user.get_username()
        ),
        collector_phone="",

        subject_name=subject_name,
        subject_phone=subject_phone,
        contact_person_name=contact_person_name,

        latitude=latitude,
        longitude=longitude,

        location_name=location_name,
        location_address=location_address,
        location_description=location_description,

        source="manual",
        source_url="",
        source_metadata={
            "entry_method": "gis_map",
            "submitted_by_user_id": request.user.pk,
        },

        status="pending_review",
    )

    try:
        with transaction.atomic():
            record.full_clean()
            record.save()

            WhatsAppLocationRecordHistory.objects.create(
                organization=organization,
                location_record=record,
                reference=record.reference,
                action="created",
                actor=request.user,
                reason="Location manually created from GIS map.",
                new_values={
                    "subject_name": record.subject_name,
                    "subject_phone": record.subject_phone,
                    "contact_person_name": record.contact_person_name,
                    "latitude": str(record.latitude),
                    "longitude": str(record.longitude),
                    "location_name": record.location_name,
                    "location_address": record.location_address,
                    "source": record.source,
                    "status": record.status,
                },
            )

    except ValidationError as exc:
        if hasattr(exc, "message_dict"):
            errors = exc.message_dict
        else:
            errors = {"error": exc.messages}

        return JsonResponse(
            {"success": False, "errors": errors},
            status=400,
        )

    return JsonResponse(
        {
            "success": True,
            "message": "Location created and submitted for review.",
            "reference": str(record.reference),
            "status": record.status,
            "latitude": str(record.latitude),
            "longitude": str(record.longitude),
        },
        status=201,
    )


@login_required
def gis_update_location(request, reference):
    """
    Update an existing GIS location.

    All active organization members can edit locations
    belonging to their active organization.

    Every change is recorded in the location history.
    """

    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        return JsonResponse(
            {"success": False, "error": "No active organization."},
            status=403,
        )

    is_active_member = OrganizationMember.objects.filter(
        organization=organization,
        user=request.user,
        is_active=True,
    ).exists()

    if not is_active_member:
        return JsonResponse(
            {
                "success": False,
                "error": "You are not an active member of this organization.",
            },
            status=403,
        )

    try:
        with transaction.atomic():
            record = (
                WhatsAppLocationRecord.objects
                .select_for_update()
                .get(
                    reference=reference,
                    organization=organization,
                    is_deleted=False,
                )
            )

            old_values = {
                "subject_name": record.subject_name,
                "subject_phone": record.subject_phone,
                "contact_person_name": record.contact_person_name,
                "latitude": str(record.latitude),
                "longitude": str(record.longitude),
                "location_name": record.location_name,
                "location_address": record.location_address,
                "location_description": record.location_description,
            }

            subject_name = request.POST.get(
                "subject_name",
                record.subject_name,
            ).strip()

            subject_phone = request.POST.get(
                "subject_phone",
                record.subject_phone,
            ).strip()

            contact_person_name = request.POST.get(
                "contact_person_name",
                record.contact_person_name,
            ).strip()

            location_name = request.POST.get(
                "location_name",
                record.location_name,
            ).strip()

            location_address = request.POST.get(
                "location_address",
                record.location_address,
            ).strip()

            location_description = request.POST.get(
                "location_description",
                record.location_description,
            ).strip()

            if not subject_name:
                return JsonResponse(
                    {
                        "success": False,
                        "error": "Subject name is required.",
                    },
                    status=400,
                )

            latitude_input = request.POST.get(
                "latitude",
                str(record.latitude),
            ).strip()

            longitude_input = request.POST.get(
                "longitude",
                str(record.longitude),
            ).strip()

            try:
                latitude = Decimal(latitude_input)
                longitude = Decimal(longitude_input)

                if not latitude.is_finite() or not longitude.is_finite():
                    raise InvalidOperation

            except (InvalidOperation, TypeError, ValueError):
                return JsonResponse(
                    {
                        "success": False,
                        "error": "Enter valid latitude and longitude values.",
                    },
                    status=400,
                )

            record.subject_name = subject_name
            record.subject_phone = subject_phone
            record.contact_person_name = contact_person_name
            record.location_name = location_name
            record.location_address = location_address
            record.location_description = location_description
            record.latitude = latitude
            record.longitude = longitude

            record.full_clean()
            record.save()

            new_values = {
                "subject_name": record.subject_name,
                "subject_phone": record.subject_phone,
                "latitude": str(record.latitude),
                "longitude": str(record.longitude),
                "location_name": record.location_name,
                "location_address": record.location_address,
                "location_description": record.location_description,
            }

            coordinates_changed = (
                old_values["latitude"] != new_values["latitude"]
                or old_values["longitude"] != new_values["longitude"]
            )

            action = (
                "moved"
                if coordinates_changed
                else "updated"
            )

            WhatsAppLocationRecordHistory.objects.create(
                organization=organization,
                location_record=record,
                reference=record.reference,
                action=action,
                actor=request.user,
                reason="Location updated from GIS map.",
                old_values=old_values,
                new_values=new_values,
            )

    except WhatsAppLocationRecord.DoesNotExist:
        return JsonResponse(
            {
                "success": False,
                "error": "Location not found or no longer available.",
            },
            status=404,
        )

    except ValidationError as exc:
        if hasattr(exc, "message_dict"):
            errors = exc.message_dict
        else:
            errors = {"error": exc.messages}

        return JsonResponse(
            {"success": False, "errors": errors},
            status=400,
        )

    return JsonResponse({
        "success": True,
        "message": "Location updated successfully.",
        "reference": str(record.reference),
        "action": action,
        "latitude": str(record.latitude),
        "longitude": str(record.longitude),
    })


@login_required
def gis_review_location(request, reference):
    """
    Approve or reject a GIS location.

    Only active organization owners and administrators
    can review locations.
    """

    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        return JsonResponse(
            {"success": False, "error": "No active organization."},
            status=403,
        )

    # Only active owners and administrators may review.
    is_authorized = OrganizationMember.objects.filter(
        organization=organization,
        user=request.user,
        is_active=True,
        role__in=["owner", "admin"],
    ).exists()

    if not is_authorized:
        return JsonResponse(
            {
                "success": False,
                "error": "Only organization owners and administrators can review locations.",
            },
            status=403,
        )

    action = request.POST.get("action", "").strip().lower()
    reason = request.POST.get("reason", "").strip()

    if action not in ["approve", "reject"]:
        return JsonResponse(
            {
                "success": False,
                "error": "Invalid review action. Use approve or reject.",
            },
            status=400,
        )

    if action == "reject" and not reason:
        return JsonResponse(
            {
                "success": False,
                "error": "Please provide a reason for rejecting this location.",
            },
            status=400,
        )

    try:
        with transaction.atomic():
            record = (
                WhatsAppLocationRecord.objects
                .select_for_update()
                .get(
                    reference=reference,
                    organization=organization,
                    is_deleted=False,
                )
            )

            if record.status != "pending_review":
                return JsonResponse(
                    {
                        "success": False,
                        "error": "This location has already been reviewed.",
                    },
                    status=400,
                )

            old_values = {
                "status": record.status,
                "review_reason": record.review_reason,
                "reviewed_by": (
                    record.reviewed_by_id
                    if record.reviewed_by_id
                    else None
                ),
                "reviewed_at": (
                    record.reviewed_at.isoformat()
                    if record.reviewed_at
                    else None
                ),
            }

            if action == "approve":
                record.status = "approved"
                history_action = "approved"
                message = "Location approved successfully."

            else:
                record.status = "rejected"
                history_action = "rejected"
                message = "Location rejected successfully."

            record.review_reason = reason
            record.reviewed_by = request.user
            record.reviewed_at = timezone.now()

            record.save()

            new_values = {
                "status": record.status,
                "review_reason": record.review_reason,
                "reviewed_by": request.user.pk,
                "reviewed_at": record.reviewed_at.isoformat(),
            }

            WhatsAppLocationRecordHistory.objects.create(
                organization=organization,
                location_record=record,
                reference=record.reference,
                action=history_action,
                actor=request.user,
                reason=reason,
                old_values=old_values,
                new_values=new_values,
            )

    except WhatsAppLocationRecord.DoesNotExist:
        return JsonResponse(
            {
                "success": False,
                "error": "Location not found or no longer available.",
            },
            status=404,
        )

    return JsonResponse({
        "success": True,
        "message": message,
        "reference": str(record.reference),
        "status": record.status,
        "reviewed_at": record.reviewed_at.isoformat(),
    })


@login_required
def gis_delete_location(request, reference):
    """
    Soft-delete a GIS location.

    Only active organization owners and administrators
    can delete locations.

    The record and its history remain in the database.
    """

    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        return JsonResponse(
            {"success": False, "error": "No active organization."},
            status=403,
        )

    # Only active owners and administrators may delete.
    is_authorized = bool(
        is_platform_administrator(request.user)
        or OrganizationMember.objects.filter(
            organization=organization,
            user=request.user,
            is_active=True,
        ).exists()
    )

    if not is_authorized:
        return JsonResponse(
            {
                "success": False,
                "error": "Only organization owners and administrators can delete locations.",
            },
            status=403,
        )

    reason = request.POST.get("reason", "").strip()

    try:
        with transaction.atomic():
            record = (
                WhatsAppLocationRecord.objects
                .select_for_update()
                .get(
                    reference=reference,
                    organization=organization,
                    is_deleted=False,
                )
            )

            old_values = {
                "subject_name": record.subject_name,
                "subject_phone": record.subject_phone,
                "latitude": str(record.latitude),
                "longitude": str(record.longitude),
                "location_name": record.location_name,
                "location_address": record.location_address,
                "status": record.status,
                "is_deleted": record.is_deleted,
            }

            record.is_deleted = True
            record.deleted_by = request.user
            record.deleted_at = timezone.now()
            record.save(
                update_fields=[
                    "is_deleted",
                    "deleted_by",
                    "deleted_at",
                    "updated_at",
                ]
            )

            new_values = {
                "is_deleted": record.is_deleted,
                "deleted_by": request.user.pk,
                "deleted_at": record.deleted_at.isoformat(),
            }

            WhatsAppLocationRecordHistory.objects.create(
                organization=organization,
                location_record=record,
                reference=record.reference,
                action="deleted",
                actor=request.user,
                reason=reason or "Location soft-deleted from GIS map.",
                old_values=old_values,
                new_values=new_values,
            )

    except WhatsAppLocationRecord.DoesNotExist:
        return JsonResponse(
            {
                "success": False,
                "error": "Location not found or already deleted.",
            },
            status=404,
        )

    return JsonResponse({
        "success": True,
        "message": "Location deleted successfully.",
        "reference": str(record.reference),
        "deleted_at": record.deleted_at.isoformat(),
    })


@login_required
def gis_location_history(request, reference):
    """
    Return the audit history for one GIS location.

    All active members of the organization can view its history.
    History is retained even after a location is soft-deleted.
    """

    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        return JsonResponse(
            {"success": False, "error": "No active organization."},
            status=403,
        )

    is_active_member = OrganizationMember.objects.filter(
        organization=organization,
        user=request.user,
        is_active=True,
    ).exists()

    if not is_active_member:
        return JsonResponse(
            {
                "success": False,
                "error": "You are not an active member of this organization.",
            },
            status=403,
        )

    history_records = (
        WhatsAppLocationRecordHistory.objects
        .filter(
            organization=organization,
            reference=reference,
        )
        .select_related("actor")
        .order_by("-created_at")
    )

    history = []

    for entry in history_records:
        actor_name = None

        if entry.actor:
            actor_name = (
                entry.actor.get_full_name()
                or entry.actor.get_username()
            )

        history.append({
            "action": entry.action,
            "action_label": entry.get_action_display(),
            "actor": actor_name,
            "reason": entry.reason,
            "old_values": entry.old_values,
            "new_values": entry.new_values,
            "created_at": entry.created_at.isoformat(),
        })

    return JsonResponse({
        "success": True,
        "reference": str(reference),
        "count": len(history),
        "history": history,
    })


@login_required
def gis_export_csv(request):
    """
    Export active GIS locations for the current organization as CSV.

    Supports the map's status and text search filters.
    Soft-deleted records are excluded.
    """

    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        return JsonResponse(
            {"success": False, "error": "No active organization."},
            status=403,
        )

    is_active_member = OrganizationMember.objects.filter(
        organization=organization,
        user=request.user,
        is_active=True,
    ).exists()

    if not is_active_member:
        return JsonResponse(
            {
                "success": False,
                "error": "You are not an active member of this organization.",
            },
            status=403,
        )

    records = WhatsAppLocationRecord.objects.filter(
        organization=organization,
        is_deleted=False,
        location__isnull=False,
    ).order_by("-created_at")

    # Apply the same status filter used by the map.
    status = request.GET.get("status", "").strip()

    valid_statuses = {
        value
        for value, label in WhatsAppLocationRecord.STATUS_CHOICES
    }

    if status:
        if status not in valid_statuses:
            return JsonResponse(
                {"success": False, "error": "Invalid status filter."},
                status=400,
            )

        records = records.filter(status=status)

    # Apply the same text search used by the map.
    search = request.GET.get("q", "").strip()

    if search:
        from django.db.models import Q

        records = records.filter(
            Q(subject_name__icontains=search)
            | Q(subject_phone__icontains=search)
            | Q(collector_name__icontains=search)
            | Q(collector_phone__icontains=search)
            | Q(location_name__icontains=search)
            | Q(location_address__icontains=search)
            | Q(location_description__icontains=search)
        )

    response = HttpResponse(
        content_type="text/csv; charset=utf-8",
    )

    response["Content-Disposition"] = (
        'attachment; filename="gis_locations.csv"'
    )

    # UTF-8 BOM helps Excel recognize the CSV encoding.
    response.write("\ufeff")

    writer = csv.writer(response)

    writer.writerow([
        "Reference",
        "Subject Name",
        "Subject Phone",
        "Contact Person",
        "Collector Name",
        "Collector Phone",
        "Location Name",
        "Address",
        "Description",
        "Latitude",
        "Longitude",
        "Accuracy (meters)",
        "Source",
        "Status",
        "Collected At",
        "Created At",
    ])

    for record in records.iterator():
        writer.writerow([
            str(record.reference),
            record.subject_name,
            record.subject_phone,
            record.contact_person_name,
            record.collector_name,
            record.collector_phone,
            record.location_name,
            record.location_address,
            record.location_description,
            str(record.latitude),
            str(record.longitude),
            (
                str(record.accuracy_meters)
                if record.accuracy_meters is not None
                else ""
            ),
            record.get_source_display(),
            record.get_status_display(),
            (
                record.collected_at.isoformat()
                if record.collected_at
                else ""
            ),
            record.created_at.isoformat(),
        ])

    return response


@login_required
def request_dashboard(request):
    """
    Main internal dashboard for business requests.
    Users see requests belonging to their organization.
    """

    organization = get_user_organization(
        request.user, request=request,
    )

    if not organization:
        messages.error(
            request,
            "Your account is not connected to a business organization."
        )
        return redirect("business_requests:business_dashboard")

    # ---------------------------------------------------------
    # REQUESTS FOR THIS ORGANIZATION
    # ---------------------------------------------------------

    requests = (
        BusinessRequest.objects
        .select_related(
            "customer",
            "customer__organization",
            "category",
            "department",
            "product",
        )
        .prefetch_related(
            "assignments__assigned_to",
            "workflow_steps__assigned_to",
        )
        .filter(
            customer__organization_id=organization.id
        )
        .order_by("-created_at")
    )

    # ---------------------------------------------------------
    # FILTERS
    # ---------------------------------------------------------

    status = request.GET.get("status", "").strip()
    department_id = request.GET.get("department", "").strip()
    request_type = request.GET.get("type", "").strip()

    if status:
        requests = requests.filter(status=status)

    if department_id:
        requests = requests.filter(
            department_id=department_id,
            department__organization_id=organization.id,
        )

    # General website inquiries have no product or category.
    if request_type == "general_inquiry":
        requests = requests.filter(
            source="website",
            product__isnull=True,
            category__isnull=True,
        )

    # Product quote requests have a product attached.
    elif request_type == "product_quote":
        requests = requests.filter(
            source="website",
            product__isnull=False,
        )

    # ---------------------------------------------------------
    # ORGANIZATION DEPARTMENTS
    # ---------------------------------------------------------

    departments = (
        Department.objects
        .filter(
            organization_id=organization.id,
            is_active=True,
        )
        .order_by("name")
    )

    # ---------------------------------------------------------
    # DASHBOARD CONTEXT
    # ---------------------------------------------------------

    context = {
        "organization": organization,
        "requests": requests,
        "departments": departments,
        "selected_status": status,
        "selected_department": department_id,
        "selected_type": request_type,
        "status_choices": BusinessRequest.STATUS_CHOICES,
    }

    return render(
        request,
        "business_requests/dashboard.html",
        context,
    )

@login_required
def my_requests(request):
    """
    Display business requests assigned to the currently logged-in staff member.

    Staff can only see requests:
    - assigned to them
    - belonging to their organization
    - through a current assignment
    """

    organization = get_user_organization(request.user,request=request,)

    if not organization:
        messages.error(
            request,
            "Your account is not connected to a business organization."
        )
        return redirect(
            "business_requests:business_dashboard"
        )

    # ---------------------------------------------------------
    # REQUESTS CURRENTLY ASSIGNED TO THIS USER
    # ---------------------------------------------------------

    requests = (
        BusinessRequest.objects
        .select_related(
            "customer",
            "customer__organization",
            "department",
            "category",
        )
        .filter(
            customer__organization=organization,
            assignments__assigned_to=request.user,
            assignments__is_current=True,
        )
        .distinct()
        .order_by("-created_at")
    )

    # ---------------------------------------------------------
    # OPTIONAL STATUS FILTER
    # ---------------------------------------------------------

    status = request.GET.get("status", "").strip()

    if status:
        requests = requests.filter(
            status=status
        )

    # ---------------------------------------------------------
    # COUNTS
    # ---------------------------------------------------------

    all_count = (
        BusinessRequest.objects
        .filter(
            customer__organization=organization,
            assignments__assigned_to=request.user,
            assignments__is_current=True,
        )
        .distinct()
        .count()
    )

    new_count = (
        BusinessRequest.objects
        .filter(
            customer__organization=organization,
            assignments__assigned_to=request.user,
            assignments__is_current=True,
            status="new",
        )
        .distinct()
        .count()
    )

    in_progress_count = (
        BusinessRequest.objects
        .filter(
            customer__organization=organization,
            assignments__assigned_to=request.user,
            assignments__is_current=True,
            status="in_progress",
        )
        .distinct()
        .count()
    )

    completed_count = (
        BusinessRequest.objects
        .filter(
            customer__organization=organization,
            assignments__assigned_to=request.user,
            assignments__is_current=True,
            status="completed",
        )
        .distinct()
        .count()
    )

    context = {
        "organization": organization,
        "requests": requests,
        "selected_status": status,

        "all_count": all_count,
        "new_count": new_count,
        "in_progress_count": in_progress_count,
        "completed_count": completed_count,

        "status_choices": BusinessRequest.STATUS_CHOICES,
    }

    return render(
        request,
        "business_requests/my_requests.html",
        context,
    )


@login_required
def request_detail(request, request_id):
    """
    Display one business request and its workflow.

    Superusers can view requests from all organizations.

    Normal users can only view requests belonging to
    their active organization.
    """

    # ---------------------------------------------------------
    # GET BUSINESS REQUEST WITH ORGANIZATION SECURITY
    # ---------------------------------------------------------

    request_queryset = (
        BusinessRequest.objects
        .select_related(
            "customer",
            "customer__organization",
            "category",
            "department",
        )
        .prefetch_related(
            "assignments__assigned_to",
            "workflow_steps__assigned_to",
        )
    )

    if not request.user.is_superuser:
        organization = get_user_organization(
            request.user,
            request=request,
        )

        if not organization:
            messages.error(
                request,
                "You are not assigned to an organization.",
            )
            return redirect("business_requests:dashboard")

        request_queryset = request_queryset.filter(
            customer__organization=organization,
        )

    business_request = get_object_or_404(
        request_queryset,
        id=request_id,
    )

    # ---------------------------------------------------------
    # ACTIVE DEPARTMENTS FOR THIS REQUEST'S ORGANIZATION
    # ---------------------------------------------------------

    departments = (
        Department.objects
        .filter(
            organization=business_request.customer.organization,
            is_active=True,
        )
        .order_by("name")
    )

    # ---------------------------------------------------------
    # STAFF AVAILABLE FOR THIS REQUEST
    # ---------------------------------------------------------

    if business_request.department:

        staff_users = (
            User.objects
            .filter(
                department_memberships__department=business_request.department,
                department_memberships__is_active=True,
                is_active=True,
            )
            .distinct()
            .order_by(
                "first_name",
                "last_name",
                "username",
            )
        )

    else:

        # No department means there are no department
        # staff members available for assignment.
        staff_users = User.objects.none()

    # ---------------------------------------------------------
    # CURRENT ASSIGNMENT
    # ---------------------------------------------------------

    current_assignment = (
        business_request.assignments
        .filter(is_current=True)
        .select_related(
            "assigned_to",
            "department",
        )
        .first()
    )

    # ---------------------------------------------------------
    # WORKFLOW
    # ---------------------------------------------------------

    workflow_steps = (
        business_request.workflow_steps
        .select_related("assigned_to")
        .order_by("step_order", "id")
    )

    # ---------------------------------------------------------
    # CONTEXT
    # ---------------------------------------------------------

    context = {
        "business_request": business_request,
        "staff_users": staff_users,
        "current_assignment": current_assignment,
        "workflow_steps": workflow_steps,
        "status_choices": BusinessRequest.STATUS_CHOICES,
        "departments": departments,
    }

    return render(
        request,
        "business_requests/request_detail.html",
        context,
    )

@login_required
@transaction.atomic
def set_request_department(request, request_id):
    """Assign an active department to a request that has none."""

    if request.method != "POST":
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    # Find the request within the user's organization.
    if request.user.is_superuser:
        business_request = get_object_or_404(
            BusinessRequest.objects.select_related(
                "customer__organization"
            ),
            id=request_id,
        )
    else:
        organization = get_user_organization(
            request.user,
            request=request,
        )

        if not organization:
            messages.error(
                request,
                "Your account is not connected to an organization.",
            )
            return redirect("business_requests:dashboard")

        business_request = get_object_or_404(
            BusinessRequest.objects.select_related(
                "customer__organization"
            ),
            id=request_id,
            customer__organization=organization,
        )

    organization = business_request.customer.organization

    # Only organization owners and admins may choose a department.
    if not request.user.is_superuser:
        permitted = OrganizationMember.objects.filter(
            organization=organization,
            user=request.user,
            is_active=True,
            role__in=["owner", "admin"],
        ).exists()

        if not permitted:
            messages.error(
                request,
                "You do not have permission to assign departments.",
            )
            return redirect(
                "business_requests:request_detail",
                request_id=request_id,
            )

    # Do not overwrite an existing department or assignment.
    if business_request.department_id:
        messages.error(
            request,
            "This request already has a department.",
        )
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    if business_request.assignments.filter(is_current=True).exists():
        messages.error(
            request,
            "This request already has a current staff assignment.",
        )
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    department_id = request.POST.get("department_id", "").strip()

    if not department_id.isdigit():
        messages.error(request, "Please select a valid department.")
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    department = get_object_or_404(
        Department,
        id=int(department_id),
        organization=organization,
        is_active=True,
    )

    business_request.department = department
    business_request.save(update_fields=["department", "updated_at"])

    messages.success(
        request,
        f"Department assigned: {department.name}. "
        "You can now assign this request to a staff member.",
    )

    return redirect(
        "business_requests:request_detail",
        request_id=request_id,
    )



@login_required
@transaction.atomic
def update_request(request, request_id):
    """
    Update the status and internal notes of a business request.

    Users can only update requests belonging to their organization.
    Superusers can update requests across organizations.
    """

    # ---------------------------------------------------------
    # ONLY POST IS ALLOWED
    # ---------------------------------------------------------

    if request.method != "POST":
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    # ---------------------------------------------------------
    # GET BUSINESS REQUEST WITH ORGANIZATION SECURITY
    # ---------------------------------------------------------

    request_queryset = BusinessRequest.objects.all()

    if not request.user.is_superuser:
        organization = get_user_organization(
            request.user,
            request=request,
        )

        if not organization:
            messages.error(
                request,
                "You are not assigned to an organization.",
            )
            return redirect("business_requests:dashboard")

        request_queryset = request_queryset.filter(
            customer__organization=organization,
        )

    business_request = get_object_or_404(
        request_queryset,
        id=request_id,
    )

    # ---------------------------------------------------------
    # STATUS
    # ---------------------------------------------------------

    status = request.POST.get("status", "").strip()

    valid_statuses = {
        value
        for value, label in BusinessRequest.STATUS_CHOICES
    }

    if status:
        if status not in valid_statuses:
            messages.error(
                request,
                "Invalid request status.",
            )
            return redirect(
                "business_requests:request_detail",
                request_id=request_id,
            )

        business_request.status = status

    # ---------------------------------------------------------
    # INTERNAL NOTES
    # ---------------------------------------------------------

    internal_notes = request.POST.get("internal_notes")

    if internal_notes is not None:
        business_request.internal_notes = internal_notes.strip()

    # ---------------------------------------------------------
    # COMPLETION DATE
    # ---------------------------------------------------------

    if status == "completed":
        if not business_request.completed_at:
            business_request.completed_at = timezone.now()
    else:
        business_request.completed_at = None

    # ---------------------------------------------------------
    # SAVE
    # ---------------------------------------------------------

    business_request.save(
        update_fields=[
            "status",
            "internal_notes",
            "completed_at",
            "updated_at",
        ]
    )

    # ---------------------------------------------------------
    # SUCCESS
    # ---------------------------------------------------------

    messages.success(
        request,
        f"Request #{business_request.id} has been updated successfully.",
    )

    return redirect(
        "business_requests:request_detail",
        request_id=request_id,
    )
@login_required
def send_request_whatsapp_message(request, request_id):
    """
    Send a WhatsApp message to the customer attached to a business request.

    In local development, use WhatsApp credentials from settings/.env even
    when no WhatsAppPhoneNumber record exists in the local database.
    """
    from django.conf import settings


    print("====================================================")
    print("SEND REQUEST WHATSAPP VIEW STARTED")
    print("REQUEST ID:", request_id)
    print("HTTP METHOD:", request.method)
    print("USER:", request.user.username)
    print("====================================================")

    if request.method != "POST":
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    # ---------------------------------------------------------
    # GET BUSINESS REQUEST WITH ORGANIZATION SECURITY
    # ---------------------------------------------------------

    request_queryset = (
        BusinessRequest.objects
        .select_related(
            "customer",
            "customer__organization",
            "department",
        )
    )

    if not request.user.is_superuser:
        organization = get_user_organization(
            request.user,
            request=request,
        )

        if not organization:
            messages.error(
                request,
                "Your account is not connected to an organization.",
            )
            return redirect("business_requests:business_dashboard")

        request_queryset = request_queryset.filter(
            customer__organization=organization,
        )

    business_request = get_object_or_404(
        request_queryset,
        id=request_id,
    )

    # ---------------------------------------------------------
    # VALIDATE MESSAGE AND CUSTOMER
    # ---------------------------------------------------------

    message_text = request.POST.get("message", "").strip()

    if not message_text:
        messages.error(
            request,
            "Please enter a message before sending.",
        )
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    customer = business_request.customer

    if not customer or not customer.phone:
        messages.error(
            request,
            "The customer does not have a WhatsApp phone number.",
        )
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    print("CUSTOMER:", customer.name)
    print("CUSTOMER PHONE:", customer.phone)
    print("CUSTOMER ORGANIZATION:", customer.organization)

    # ---------------------------------------------------------
    # FIND EXISTING CONVERSATION
    # ---------------------------------------------------------

    conversation = (
        Conversation.objects
        .select_related(
            "organization",
            "whatsapp_phone_number",
            "customer",
        )
        .filter(
            organization=customer.organization,
            customer=customer,
            phone_number=customer.phone,
            status="active",
        )
        .order_by("-last_message_at", "-id")
        .first()
    )

    whatsapp_phone = None

    if conversation:
        whatsapp_phone = conversation.whatsapp_phone_number

        if conversation.business_request_id != business_request.id:
            conversation.business_request = business_request
            conversation.save(
                update_fields=["business_request"]
            )

    else:
        # -----------------------------------------------------
        # FIND THE ORGANIZATION'S CONNECTED WHATSAPP PHONE
        # -----------------------------------------------------

        whatsapp_phone = (
            WhatsAppPhoneNumber.objects
            .select_related(
                "whatsapp_business_account",
                "organization",
            )
            .filter(
                organization=customer.organization,
                status="connected",
                is_active=True,
            )
            .order_by("-is_default", "id")
            .first()
        )

        # In local development only, a database phone record is
        # optional because send_whatsapp_message() can use .env.
        if not whatsapp_phone and not settings.DEBUG:
            messages.error(
                request,
                "No active WhatsApp phone number is connected to this business.",
            )
            return redirect(
                "business_requests:request_detail",
                request_id=request_id,
            )

        if whatsapp_phone:
            print("WHATSAPP PHONE:", whatsapp_phone.phone_number)
            print("PHONE NUMBER ID:", whatsapp_phone.phone_number_id)
        else:
            print(
                "LOCAL DEVELOPMENT: Using WhatsApp settings from .env"
            )

        conversation = Conversation.objects.create(
            organization=customer.organization,
            whatsapp_phone_number=whatsapp_phone,
            customer=customer,
            phone_number=customer.phone,
            business_request=business_request,
            status="active",
        )

    print("CONVERSATION ID:", conversation.id)
    print("CONVERSATION PHONE:", conversation.phone_number)

    # ---------------------------------------------------------
    # SEND WHATSAPP MESSAGE
    # ---------------------------------------------------------

    try:
        response = send_whatsapp_message(
            conversation.whatsapp_phone_number,
            customer.phone,
            message_text,
        )
    except Exception as exc:
        print("WHATSAPP SEND EXCEPTION:", type(exc).__name__, str(exc))
        messages.error(
            request,
            "An error occurred while sending the WhatsApp message.",
        )
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    if response is None:
        messages.error(
            request,
            "WhatsApp message could not be sent. Check the server console for details.",
        )
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    print("META RESPONSE STATUS:", response.status_code)
    print("META RESPONSE:", response.text)

    if response.status_code not in (200, 201):
        messages.error(
            request,
            "WhatsApp rejected the message. Check the server console for the Meta error.",
        )
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    # ---------------------------------------------------------
    # READ META RESPONSE
    # ---------------------------------------------------------

    try:
        response_data = response.json()
    except ValueError:
        response_data = {"raw_response": response.text}

    whatsapp_message_id = (
        response_data.get("messages", [{}])[0].get("id")
        if isinstance(response_data.get("messages"), list)
        and response_data.get("messages")
        else None
    )

    # ---------------------------------------------------------
    # SAVE OUTGOING MESSAGE
    # ---------------------------------------------------------

    try:
        outgoing_message = Message.objects.create(
            organization=customer.organization,
            conversation=conversation,
            direction="outgoing",
            sender_type="agent",
            message_type="text",
            content=message_text,
            whatsapp_message_id=whatsapp_message_id,
            delivery_status="sent",
            metadata={
                "source": "business_request",
                "business_request_id": business_request.id,
                "sent_by_user_id": request.user.id,
                "sent_by_username": request.user.username,
                "whatsapp_response": response_data,
            },
        )
    except Exception as exc:
        print(
            "DATABASE ERROR SAVING OUTGOING MESSAGE:",
            type(exc).__name__,
            str(exc),
        )
        messages.error(
            request,
            "WhatsApp accepted the message, but it could not be saved to the database.",
        )
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    conversation.last_message_at = timezone.now()
    conversation.save(update_fields=["last_message_at"])

    print("OUTGOING MESSAGE SAVED:", outgoing_message.id)
    print("WHATSAPP MESSAGE ID:", whatsapp_message_id)

    messages.success(
        request,
        "WhatsApp accepted the message for sending.",
    )

    return redirect(
        "business_requests:request_detail",
        request_id=request_id,
    )

@login_required
@transaction.atomic
def assign_request(request, request_id):
    """
    Assign a business request to an active staff member belonging to
    the request's department, then attempt a WhatsApp notification.
    """
    from django.conf import settings

    if request.method != "POST":
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    # ---------------------------------------------------------
    # GET BUSINESS REQUEST WITH ORGANIZATION SECURITY
    # ---------------------------------------------------------

    request_queryset = (
        BusinessRequest.objects
        .select_related(
            "customer",
            "customer__organization",
            "department",
        )
    )

    if not request.user.is_superuser:
        organization = get_user_organization(
            request.user,
            request=request,
        )

        if not organization:
            messages.error(
                request,
                "You are not assigned to an organization.",
            )
            return redirect("business_requests:dashboard")

        request_queryset = request_queryset.filter(
            customer__organization=organization,
        )

    business_request = get_object_or_404(
        request_queryset,
        id=request_id,
    )

    # ---------------------------------------------------------
    # CHECK DEPARTMENT
    # ---------------------------------------------------------

    if not business_request.department:
        messages.error(
            request,
            "This request does not have a department assigned.",
        )
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    # ---------------------------------------------------------
    # VALIDATE STAFF SELECTION
    # ---------------------------------------------------------

    staff_id = request.POST.get("staff_id")

    if not staff_id:
        messages.error(request, "Please select a staff member.")
        return redirect(
            "business_requests:request_detail",
            request_id=request_id,
        )

    staff_user = get_object_or_404(
        User,
        id=staff_id,
        is_active=True,
        department_memberships__department=business_request.department,
        department_memberships__is_active=True,
        organization_memberships__organization=business_request.department.organization,
        organization_memberships__is_active=True,
    )

    # ---------------------------------------------------------
    # UPDATE ASSIGNMENT
    # ---------------------------------------------------------

    from business_requests.services.workflow import (
        create_manual_request_assignment,
    )
    assignment = create_manual_request_assignment(
        business_request,
        staff_user,
        request.user,
    )
    if assignment is None:
        messages.error(request, "The assignment could not be created because the organization workflow configuration is missing.")
        return redirect("business_requests:request_detail", request_id=request_id)

    # ---------------------------------------------------------
    # NOTIFY ASSIGNED STAFF ON WHATSAPP
    # ---------------------------------------------------------

    staff_contact = StaffContact.objects.filter(
        user=staff_user
    ).first()

    if (
        not staff_contact
        or not (staff_contact.whatsapp_number or "").strip()
    ):
        messages.warning(
            request,
            (
                f"{staff_user.get_full_name() or staff_user.username} "
                "was assigned successfully, but no WhatsApp number is saved "
                "for this staff member."
            ),
        )
    else:
        organization = business_request.customer.organization

        whatsapp_phone = (
            WhatsAppPhoneNumber.objects
            .filter(
                organization=organization,
                status="connected",
                is_active=True,
            )
            .order_by("-is_default", "id")
            .first()
        )

        if not whatsapp_phone and not settings.DEBUG:
            messages.warning(
                request,
                (
                    "The request was assigned successfully, but this "
                    "organization has no active WhatsApp connection. "
                    "The staff member was not notified."
                ),
            )
        else:
            from business_requests.services.workflow import (
                format_assignment_whatsapp_message,
            )
            notification_text = format_assignment_whatsapp_message(
                business_request,
                staff_user,
            )

            staff_name = staff_user.get_full_name() or staff_user.username

            if not notification_text:
                messages.warning(
                    request,
                    "The request was assigned successfully, but the WhatsApp assignment message is not configured.",
                )
            else:
                try:
                    whatsapp_response = send_whatsapp_message(
                        whatsapp_phone,
                        staff_contact.whatsapp_number.strip(),
                        notification_text,
                    )

                    if (
                        whatsapp_response is not None
                        and getattr(whatsapp_response, "status_code", None) in (200, 201)
                    ):
                        messages.success(
                            request,
                            f"WhatsApp accepted the notification for {staff_name}.",
                        )
                    else:
                        response_status = getattr(
                            whatsapp_response,
                            "status_code",
                            "no response",
                        )
                        response_text = getattr(whatsapp_response, "text", "")
                        print(
                            "STAFF WHATSAPP NOTIFICATION FAILED:",
                            response_status,
                            response_text,
                        )
                        messages.warning(
                            request,
                            (
                                "The request was assigned successfully, but "
                                "WhatsApp could not accept the notification. "
                                "Check the server console for details."
                            ),
                        )
                except Exception:
                    import logging
                    logging.getLogger(__name__).exception(
                        "WhatsApp notification failed for request %s assigned to user %s",
                        business_request.id,
                        staff_user.id,
                    )
                    messages.warning(
                        request,
                        (
                            "The request was assigned successfully, but an error "
                            "occurred while notifying the staff member on WhatsApp."
                        ),
                    )

    # ---------------------------------------------------------
    # SUCCESS
    # ---------------------------------------------------------

    staff_name = (
        staff_user.get_full_name() or staff_user.username
    )

    messages.success(
        request,
        (
            f"Request #{business_request.id} has been "
            f"assigned to {staff_name}."
        ),
    )

    return redirect(
        "business_requests:request_detail",
        request_id=request_id,
    )

@login_required
def staff_management(request):
    """
    User & Role Management for the current organization.
    Only Owners and Admins can manage organization users.
    """

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        messages.error(
            request,
            "Your account is not connected to an organization."
        )
        return redirect(
            "business_requests:business_dashboard"
        )

    # ---------------------------------------------------------
    # CHECK USER MANAGEMENT PERMISSION
    # ---------------------------------------------------------

    membership = (
        OrganizationMember.objects
        .filter(
            organization=organization,
            user=request.user,
            is_active=True,
        )
        .first()
    )

    # Superusers are allowed.
    # Organization Owners and Admins are allowed.
    # Everyone else is denied.
    if not request.user.is_superuser:

        if not membership or membership.role not in [
            "owner",
            "admin",
        ]:
            messages.error(
                request,
                "You do not have permission to manage users."
            )

            return redirect(
                "business_requests:business_dashboard"
            )

    # ---------------------------------------------------------
    # ORGANIZATION MEMBERS
    # ---------------------------------------------------------

    memberships = (
        OrganizationMember.objects
        .filter(
            organization=organization,

        )
        .select_related(
            "user",
            "organization",
        )
        .order_by("user__username")
    )

    # ---------------------------------------------------------
    # BUILD USER INFORMATION
    # ---------------------------------------------------------

    user_rows = []

    for member in memberships:

        department_membership = (
            DepartmentMember.objects
            .filter(
                user=member.user,
                department__organization=organization,
                is_active=True,
            )
            .select_related("department")
            .first()
        )

        user_rows.append({
            "membership": member,
            "user": member.user,
            "department_membership": department_membership,
            "staff_contact": StaffContact.objects.filter(
                user=member.user
            ).first(),
        })

    # ---------------------------------------------------------
    # DEPARTMENTS
    # ---------------------------------------------------------

    departments = (
        Department.objects
        .filter(
            organization=organization,
            is_active=True,
        )
        .order_by("name")
    )

    context = {
        "organization": organization,
        "user_rows": user_rows,
        "memberships": memberships,
        "departments": departments,
        "can_manage_users": True,
    }

    return render(
        request,
        "business_requests/staff.html",
        context,
    )



@login_required
def add_department_member(request):
    """
    Create a user for the current organization and assign
    an organization role and optional department role.
    """

    # ---------------------------------------------------------
    # DETERMINE ORGANIZATION
    # ---------------------------------------------------------

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        messages.error(
            request,
            "Your account is not connected to an organization."
        )

        return redirect(
            "business_requests:business_dashboard"
        )

    # ---------------------------------------------------------
    # CHECK PERMISSION
    # ---------------------------------------------------------

    membership = (
        OrganizationMember.objects
        .filter(
            organization=organization,
            user=request.user,
            is_active=True,
        )
        .first()
    )

    if not request.user.is_superuser:

        if not membership or membership.role not in [
            "owner",
            "admin",
        ]:
            messages.error(
                request,
                "You do not have permission to create users."
            )

            return redirect(
                "business_requests:staff_management"
            )

    # ---------------------------------------------------------
    # ORGANIZATION ROLES
    # ---------------------------------------------------------

    organization_roles = [
        (
            "admin",
            "Admin",
            "Full operational access, except ownership control.",
        ),
        (
            "manager",
            "Manager",
            "Manages day-to-day operations and assigned teams.",
        ),
        (
            "agent",
            "Agent",
            "Handles customers, requests and assigned work.",
        ),
        (
            "staff",
            "Staff",
            "Performs assigned operational duties.",
        ),
        (
            "viewer",
            "Viewer",
            "Read-only access to permitted information.",
        ),
    ]

    # ---------------------------------------------------------
    # DEPARTMENT ROLES
    # ---------------------------------------------------------

    department_roles = [
        ("manager", "Manager"),
        ("agent", "Agent"),
        ("staff", "Staff"),
        ("viewer", "Viewer"),
    ]

    # ---------------------------------------------------------
    # DEPARTMENTS
    # ---------------------------------------------------------

    departments = (
        Department.objects
        .filter(
            organization=organization,
            is_active=True,
        )
        .order_by("name")
    )

    # ---------------------------------------------------------
    # POST
    # ---------------------------------------------------------

    if request.method == "POST":

        username = request.POST.get(
            "username",
            "",
        ).strip()

        first_name = request.POST.get(
            "first_name",
            "",
        ).strip()

        last_name = request.POST.get(
            "last_name",
            "",
        ).strip()

        email = request.POST.get(
            "email",
            "",
        ).strip()

        whatsapp_number = request.POST.get(
            "whatsapp_number",
            "",
        ).strip()

        password = request.POST.get(
            "password",
            "",
        )

        password_confirm = request.POST.get(
            "password_confirm",
            "",
        )

        organization_role = request.POST.get(
            "organization_role",
            "staff",
        ).strip()

        department_id = request.POST.get(
            "department_id",
            "",
        ).strip()

        department_role = request.POST.get(
            "department_role",
            "",
        ).strip()

        errors = []

        # -----------------------------------------------------
        # VALIDATE ORGANIZATION ROLE
        # -----------------------------------------------------

        valid_organization_roles = {
            "admin",
            "manager",
            "agent",
            "staff",
            "viewer",
        }

        if organization_role not in valid_organization_roles:
            errors.append(
                "Please select a valid organization role."
            )

        # -----------------------------------------------------
        # VALIDATE BASIC INFORMATION
        # -----------------------------------------------------

        if not username:
            errors.append(
                "Username is required."
            )

        if not email:
            errors.append(
                "Email address is required."
            )

        if not password:
            errors.append(
                "Password is required."
            )
        elif len(password) < 8:
            errors.append(
                "Password must contain at least 8 characters."
            )

        if password != password_confirm:
            errors.append(
                "Passwords do not match."
            )

        # -----------------------------------------------------
        # USERNAME
        # -----------------------------------------------------

        if username and User.objects.filter(
            username__iexact=username
        ).exists():

            errors.append(
                "A user with this username already exists."
            )

        # -----------------------------------------------------
        # EMAIL
        # -----------------------------------------------------

        if email and User.objects.filter(
            email__iexact=email
        ).exists():

            errors.append(
                "A user with this email address already exists."
            )

        # -----------------------------------------------------
        # DEPARTMENT
        # -----------------------------------------------------

        department = None

        if department_id:

            try:

                department = Department.objects.get(
                    id=department_id,
                    organization=organization,
                    is_active=True,
                )

            except Department.DoesNotExist:

                errors.append(
                    "The selected department is invalid."
                )

        # -----------------------------------------------------
        # DEPARTMENT ROLE
        # -----------------------------------------------------

        valid_department_roles = {
            "manager",
            "agent",
            "staff",
            "viewer",
        }

        if department_id:

            if department_role not in valid_department_roles:

                errors.append(
                    "Please select a valid department role."
                )

        # -----------------------------------------------------
        # DEPARTMENT REQUIREMENT
        # -----------------------------------------------------

        # Operational roles should normally have a department.
        if organization_role in {
            "manager",
            "agent",
            "staff",
        } and not department:

            errors.append(
                "Please select a department for this organization role."
            )

        # -----------------------------------------------------
        # RETURN ERRORS
        # -----------------------------------------------------

        if errors:

            for error in errors:
                messages.error(request, error)

            context = {
                "organization": organization,
                "departments": departments,
                "organization_roles": organization_roles,
                "department_roles": department_roles,
                "form_data": request.POST,
            }

            return render(
                request,
                "business_requests/add_department_member.html",
                context,
            )

        # -----------------------------------------------------
        # CREATE USER
        # -----------------------------------------------------

        try:

            with transaction.atomic():

                new_user = User.objects.create_user(
                    username=username,
                    email=email,
                    password=password,
                    first_name=first_name,
                    last_name=last_name,
                )

                new_user.is_staff = False
                new_user.is_superuser = False
                new_user.is_active = True

                new_user.save(
                    update_fields=[
                        "is_staff",
                        "is_superuser",
                        "is_active",
                    ]
                )

                # ---------------------------------------------
                # ORGANIZATION MEMBERSHIP
                # ---------------------------------------------

                OrganizationMember.objects.create(
                    organization=organization,
                    user=new_user,
                    role=organization_role,
                    is_active=True,
                )

                # ---------------------------------------------
                # DEPARTMENT MEMBERSHIP
                # ---------------------------------------------

                if department:

                    DepartmentMember.objects.create(
                        department=department,
                        user=new_user,
                        role=department_role or "staff",
                        is_active=True,
                    )

                StaffContact.objects.update_or_create(
                    user=new_user,
                    defaults={
                        "whatsapp_number": whatsapp_number,
                    },
                )

        except Exception as e:

            messages.error(
                request,
                f"Unable to create user: {e}"
            )

            context = {
                "organization": organization,
                "departments": departments,
                "organization_roles": organization_roles,
                "department_roles": department_roles,
                "form_data": request.POST,
            }

            return render(
                request,
                "business_requests/add_department_member.html",
                context,
            )

        # -----------------------------------------------------
        # SUCCESS
        # -----------------------------------------------------

        messages.success(
            request,
            f"User {new_user.username} was created successfully."
        )

        return redirect(
            "business_requests:staff_management"
        )

    # ---------------------------------------------------------
    # GET
    # ---------------------------------------------------------

    context = {
        "organization": organization,
        "departments": departments,
        "organization_roles": organization_roles,
        "department_roles": department_roles,
    }

    return render(
        request,
        "business_requests/add_department_member.html",
        context,
    )


@login_required
def edit_user(request, user_id):
    """
    Edit a user belonging to the current organization.

    Owners and Admins can edit organization users.
    The target user must belong to the current organization.
    """

    # ---------------------------------------------------------
    # DETERMINE CURRENT ORGANIZATION
    # ---------------------------------------------------------

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        messages.error(
            request,
            "Your account is not connected to an organization."
        )
        return redirect(
            "business_requests:business_dashboard"
        )

    # ---------------------------------------------------------
    # CHECK CURRENT USER PERMISSION
    # ---------------------------------------------------------

    current_membership = (
        OrganizationMember.objects
        .filter(
            organization=organization,
            user=request.user,
            is_active=True,
        )
        .first()
    )

    if not request.user.is_superuser:

        if not current_membership or current_membership.role not in [
            "owner",
            "admin",
        ]:
            messages.error(
                request,
                "You do not have permission to edit users."
            )

            return redirect(
                "business_requests:business_dashboard"
            )

    # ---------------------------------------------------------
    # GET TARGET USER'S ORGANIZATION MEMBERSHIP
    # ---------------------------------------------------------

    target_membership = get_object_or_404(
        OrganizationMember.objects.select_related("user"),
        organization=organization,
        user_id=user_id,
        is_active=True,
    )

    target_user = target_membership.user

    staff_contact = StaffContact.objects.filter(
        user=target_user
    ).first()

    # ---------------------------------------------------------
    # ORGANIZATION ROLES
    # ---------------------------------------------------------

    organization_roles = [
        (
            "admin",
            "Admin",
            "Full operational access, except ownership control.",
        ),
        (
            "manager",
            "Manager",
            "Manages day-to-day operations and assigned teams.",
        ),
        (
            "agent",
            "Agent",
            "Handles customers, requests and assigned work.",
        ),
        (
            "staff",
            "Staff",
            "Performs assigned operational duties.",
        ),
        (
            "viewer",
            "Viewer",
            "Read-only access to permitted information.",
        ),
    ]

    # ---------------------------------------------------------
    # DEPARTMENT ROLES
    # ---------------------------------------------------------

    department_roles = [
        ("manager", "Manager"),
        ("agent", "Agent"),
        ("staff", "Staff"),
        ("viewer", "Viewer"),
    ]

    # ---------------------------------------------------------
    # DEPARTMENTS
    # ---------------------------------------------------------

    departments = (
        Department.objects
        .filter(
            organization=organization,
            is_active=True,
        )
        .order_by("name")
    )

    # ---------------------------------------------------------
    # EXISTING DEPARTMENT MEMBERSHIP
    # ---------------------------------------------------------

    department_membership = (
        DepartmentMember.objects
        .filter(
            user=target_user,
            department__organization=organization,
            is_active=True,
        )
        .select_related("department")
        .first()
    )

    # ---------------------------------------------------------
    # POST
    # ---------------------------------------------------------

    if request.method == "POST":

        first_name = request.POST.get(
            "first_name",
            "",
        ).strip()

        last_name = request.POST.get(
            "last_name",
            "",
        ).strip()

        email = request.POST.get(
            "email",
            "",
        ).strip()

        whatsapp_number = request.POST.get(
            "whatsapp_number",
            "",
        ).strip()

        whatsapp_notifications_opt_in = (
        request.POST.get("whatsapp_notifications_opt_in") == "on"
        )

        organization_role = request.POST.get(
            "organization_role",
            "",
        ).strip()

        department_id = request.POST.get(
            "department_id",
            "",
        ).strip()

        department_role = request.POST.get(
            "department_role",
            "",
        ).strip()

        errors = []

        # -----------------------------------------------------
        # VALIDATE ORGANIZATION ROLE
        # -----------------------------------------------------

        valid_organization_roles = {
            "admin",
            "manager",
            "agent",
            "staff",
            "viewer",
        }

        if organization_role not in valid_organization_roles:
            errors.append(
                "Please select a valid organization role."
            )

        # -----------------------------------------------------
        # OWNER PROTECTION
        # -----------------------------------------------------
        #
        # The normal edit form cannot change an Owner.
        # Ownership changes should be handled separately.
        #
        # -----------------------------------------------------

        if target_membership.role == "owner":

            if organization_role != "owner":
                errors.append(
                    "The organization Owner cannot be changed "
                    "from this page."
                )

        # -----------------------------------------------------
        # EMAIL
        # -----------------------------------------------------

        if not email:
            errors.append(
                "Email address is required."
            )

        elif User.objects.filter(
            email__iexact=email
        ).exclude(
            id=target_user.id
        ).exists():

            errors.append(
                "Another user already uses this email address."
            )

        # -----------------------------------------------------
        # DEPARTMENT
        # -----------------------------------------------------

        department = None

        if department_id:

            try:

                department = Department.objects.get(
                    id=department_id,
                    organization=organization,
                    is_active=True,
                )

            except Department.DoesNotExist:

                errors.append(
                    "The selected department is invalid."
                )

        # -----------------------------------------------------
        # DEPARTMENT ROLE
        # -----------------------------------------------------

        valid_department_roles = {
            "manager",
            "agent",
            "staff",
            "viewer",
        }

        if department_id:

            if department_role not in valid_department_roles:

                errors.append(
                    "Please select a valid department role."
                )

        # -----------------------------------------------------
        # OPERATIONAL ROLES REQUIRE DEPARTMENT
        # -----------------------------------------------------

        if organization_role in {
            "manager",
            "agent",
            "staff",
        }:

            if not department:

                errors.append(
                    "Please select a department for this "
                    "organization role."
                )

        # -----------------------------------------------------
        # PROTECT OWNER FROM BEING ASSIGNED A DEPARTMENT
        # -----------------------------------------------------

        if organization_role == "owner":

            department = None
            department_role = ""

        # -----------------------------------------------------
        # SAVE
        # -----------------------------------------------------

        if errors:

            for error in errors:
                messages.error(
                    request,
                    error,
                )

        else:

            try:

                with transaction.atomic():

                    # -----------------------------------------
                    # UPDATE USER
                    # -----------------------------------------

                    target_user.first_name = first_name
                    target_user.last_name = last_name
                    target_user.email = email

                    target_user.save(
                        update_fields=[
                            "first_name",
                            "last_name",
                            "email",
                        ]
                    )

                    StaffContact.objects.update_or_create(
                        user=target_user,
                        defaults={
                            "whatsapp_number": whatsapp_number,
                        },
                    )



                    # -----------------------------------------
                    # UPDATE WHATSAPP HANDOVER NOTIFICATIONS
                    # -----------------------------------------

                    target_membership.phone_number = whatsapp_number
                    target_membership.whatsapp_notifications_opt_in = (
                        whatsapp_notifications_opt_in
                    )

                    target_membership.save(
                        update_fields=[
                            "phone_number",
                            "whatsapp_notifications_opt_in",
                            "updated_at",
                        ]
                    )



                    # -----------------------------------------
                    # UPDATE ORGANIZATION ROLE
                    # -----------------------------------------

                    if target_membership.role != "owner":

                        target_membership.role = organization_role

                        target_membership.save(
                            update_fields=[
                                "role",
                                "updated_at",
                            ]
                        )

                    # -----------------------------------------
                    # REMOVE EXISTING DEPARTMENT MEMBERSHIP
                    # -----------------------------------------

                    DepartmentMember.objects.filter(
                        user=target_user,
                        department__organization=organization,
                    ).update(
                        is_active=False,
                    )

                    # -----------------------------------------
                    # CREATE / RESTORE DEPARTMENT MEMBERSHIP
                    # -----------------------------------------

                    if (
                        organization_role != "owner"
                        and department
                    ):

                        department_member = (
                            DepartmentMember.objects.filter(
                                department=department,
                                user=target_user,
                            ).first()
                        )

                        if department_member:

                            department_member.role = (
                                department_role or "staff"
                            )

                            department_member.is_active = True

                            department_member.save(
                                update_fields=[
                                    "role",
                                    "is_active",
                                    "updated_at",
                                ]
                            )

                        else:

                            DepartmentMember.objects.create(
                                department=department,
                                user=target_user,
                                role=(
                                    department_role
                                    or "staff"
                                ),
                                is_active=True,
                            )

                messages.success(
                    request,
                    (
                        f"User {target_user.username} "
                        f"was updated successfully."
                    ),
                )

                return redirect(
                    "business_requests:staff_management"
                )

            except Exception as exc:

                messages.error(
                    request,
                    f"Unable to update user: {exc}",
                )

    # ---------------------------------------------------------
    # TEMPLATE
    # ---------------------------------------------------------

    context = {
        "organization": organization,
        "target_user": target_user,
        "target_membership": target_membership,
        "department_membership": department_membership,
        "staff_contact": staff_contact,
        "departments": departments,
        "organization_roles": organization_roles,
        "department_roles": department_roles,
    }

    return render(
        request,
        "business_requests/edit_user.html",
        context,
    )

@login_required
def toggle_user_status(request, user_id):
    """
    Activate or deactivate a user's membership in the current organization.

    Owners and Admins can manage user status.
    Organization Owners cannot be deactivated from this page.
    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        messages.error(
            request,
            "Your account is not connected to an organization."
        )
        return redirect(
            "business_requests:business_dashboard"
        )

    # ---------------------------------------------------------
    # CHECK CURRENT USER PERMISSION
    # ---------------------------------------------------------

    current_membership = (
        OrganizationMember.objects
        .filter(
            organization=organization,
            user=request.user,
            is_active=True,
        )
        .first()
    )

    if not request.user.is_superuser:

        if not current_membership or current_membership.role not in [
            "owner",
            "admin",
        ]:
            messages.error(
                request,
                "You do not have permission to manage user status."
            )
            return redirect(
                "business_requests:business_dashboard"
            )

    # ---------------------------------------------------------
    # GET TARGET MEMBERSHIP
    # ---------------------------------------------------------

    target_membership = get_object_or_404(
        OrganizationMember.objects.select_related("user"),
        organization=organization,
        user_id=user_id,
    )

    target_user = target_membership.user

    # ---------------------------------------------------------
    # DO NOT ALLOW OWNER DEACTIVATION
    # ---------------------------------------------------------

    if target_membership.role == "owner":

        messages.error(
            request,
            "The organization Owner cannot be deactivated."
        )

        return redirect(
            "business_requests:staff_management"
        )

    # ---------------------------------------------------------
    # TOGGLE STATUS
    # ---------------------------------------------------------

    if target_membership.is_active:

        target_membership.is_active = False

        target_membership.save(
            update_fields=[
                "is_active",
                "updated_at",
            ]
        )

        messages.success(
            request,
            f"{target_user.username} has been deactivated."
        )

    else:

        target_membership.is_active = True

        target_membership.save(
            update_fields=[
                "is_active",
                "updated_at",
            ]
        )

        messages.success(
            request,
            f"{target_user.username} has been reactivated."
        )

    return redirect(
        "business_requests:staff_management"
    )
@transaction.atomic
def business_register(request):
    """
    Register a new business and create its owner account.

    Creates:
        1. Django User
        2. Organization
        3. OrganizationMember with Owner role
    """

    if request.method == "POST":

        business_name = request.POST.get(
            "business_name",
            ""
        ).strip()

        legal_name = request.POST.get(
            "legal_name",
            ""
        ).strip()

        email = request.POST.get(
            "email",
            ""
        ).strip()

        phone = request.POST.get(
            "phone",
            ""
        ).strip()

        country_id = request.POST.get(
            "country"
        )

        city = request.POST.get(
            "city",
            ""
        ).strip()

        industry = request.POST.get(
            "industry",
            ""
        ).strip()

        username = request.POST.get(
            "username",
            ""
        ).strip()

        password = request.POST.get(
            "password",
            ""
        )

        password_confirm = request.POST.get(
            "password_confirm",
            ""
        )

        # ---------------------------------------------
        # BASIC VALIDATION
        # ---------------------------------------------

        if not business_name:
            messages.error(
                request,
                "Business name is required.",
            )

            return redirect(
                "business_requests:business_register"
            )

        if not email:
            messages.error(
                request,
                "Email address is required.",
            )

            return redirect(
                "business_requests:business_register"
            )

        if not username:
            messages.error(
                request,
                "Username is required.",
            )

            return redirect(
                "business_requests:business_register"
            )

        if not password:
            messages.error(
                request,
                "Password is required.",
            )

            return redirect(
                "business_requests:business_register"
            )

        if password != password_confirm:
            messages.error(
                request,
                "Passwords do not match.",
            )

            return redirect(
                "business_requests:business_register"
            )

        # ---------------------------------------------
        # CHECK USERNAME
        # ---------------------------------------------

        if User.objects.filter(
            username__iexact=username
        ).exists():

            messages.error(
                request,
                "That username is already in use.",
            )

            return redirect(
                "business_requests:business_register"
            )

        # ---------------------------------------------
        # CHECK EMAIL
        # ---------------------------------------------

        if User.objects.filter(
            email__iexact=email
        ).exists():

            messages.error(
                request,
                "That email address is already registered.",
            )

            return redirect(
                "business_requests:business_register"
            )

        # ---------------------------------------------
        # COUNTRY
        # ---------------------------------------------

        country = None

        if country_id:

            country = get_object_or_404(
                Country,
                id=country_id,
                is_active=True,
            )

        # ---------------------------------------------
        # CREATE USER
        # ---------------------------------------------

        user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
        )

        # ---------------------------------------------
        # CREATE ORGANIZATION
        # ---------------------------------------------

        organization = Organization.objects.create(
            name=business_name,
            legal_name=legal_name or None,
            organization_type="business",
            phone=phone or None,
            email=email,
            country=country,
            city=city or None,
            industry=industry or None,
            status="active",
            is_verified=False,
        )

        # ---------------------------------------------
        # CREATE OWNER MEMBERSHIP
        # ---------------------------------------------

        OrganizationMember.objects.create(
            organization=organization,
            user=user,
            role="owner",
            is_active=True,
        )

        # ---------------------------------------------
        # LOG USER IN
        # ---------------------------------------------

        login(
            request,
            user,
        )

        messages.success(
            request,
            (
                f"Welcome to Faltasi, "
                f"{organization.name}."
            ),
        )

        return redirect(
            "business_requests:business_dashboard"
        )

    # ---------------------------------------------
    # GET REQUEST
    # ---------------------------------------------

    countries = (
        Country.objects
        .filter(is_active=True)
        .order_by("name")
    )

    context = {
        "countries": countries,
    }

    return render(
        request,
        "business_requests/business_register.html",
        context,
    )

@login_required
def whatsapp_ai_settings(request):
    """View and update organization-level WhatsApp AI preferences."""

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        messages.error(
            request,
            "Your account is not connected to a business organization."
        )
        return redirect("business_requests:business_dashboard")

    membership = OrganizationMember.objects.filter(
        organization=organization,
        user=request.user,
        is_active=True,
    ).first()

    can_manage_settings = (
        is_platform_administrator(request.user)
        or (membership and membership.role in ["owner", "admin"])
    )

    if not can_manage_settings:
        messages.error(
            request,
            "Only organization Owners and Admins can manage WhatsApp AI settings."
        )
        return redirect("business_requests:business_dashboard")

    organization_settings = organization.settings
    if not isinstance(organization_settings, dict):
        organization_settings = {}

    ai_settings = organization_settings.get("whatsapp_ai", {})
    if not isinstance(ai_settings, dict):
        ai_settings = {}

    language_choices = {
        "sw": "Tanzanian Kiswahili",
        "en": "English",
        "auto": "Follow the customer's language",
    }
    style_choices = {
        "friendly": "Friendly and conversational",
        "professional": "Professional",
        "concise": "Short and direct",
    }

    if request.method == "POST":
        default_language = request.POST.get("default_language", "sw").strip()
        response_style = request.POST.get("response_style", "friendly").strip()
        business_instructions = request.POST.get(
            "business_instructions", ""
        ).strip()

        if default_language not in language_choices:
            messages.error(request, "Please select a valid default language.")
        elif response_style not in style_choices:
            messages.error(request, "Please select a valid response style.")
        elif len(business_instructions) > 4000:
            messages.error(request, "Business instructions cannot exceed 4,000 characters.")
        else:
            # Preserve all other organization settings; update only this namespace.
            updated_settings = dict(organization_settings)
            updated_settings["whatsapp_ai"] = {
                "enabled": request.POST.get("enabled") == "on",
                "default_language": default_language,
                "response_style": response_style,
                "business_instructions": business_instructions,
            }
            organization.settings = updated_settings
            organization.save(update_fields=["settings", "updated_at"])

            messages.success(request, "WhatsApp AI settings have been saved.")
            return redirect("business_requests:whatsapp_ai_settings")

        # Keep submitted values visible when validation fails.
        ai_settings = {
            "enabled": request.POST.get("enabled") == "on",
            "default_language": default_language,
            "response_style": response_style,
            "business_instructions": business_instructions,
        }

    context = {
        "organization": organization,
        "ai_settings": {
            "enabled": ai_settings.get("enabled", True),
            "default_language": ai_settings.get("default_language", "sw"),
            "response_style": ai_settings.get("response_style", "friendly"),
            "business_instructions": ai_settings.get("business_instructions", ""),
        },
        "language_choices": language_choices,
        "style_choices": style_choices,
    }
    return render(
        request,
        "business_requests/whatsapp_ai_settings.html",
        context,
    )


@login_required
def business_profile(request):
    """
    Display and update the logged-in user's organization profile.
    """

    organization = get_user_organization(
        request.user,
        request=request,
    )

    if not organization:
        messages.error(
            request,
            "Your account is not connected to a business organization."
        )
        return redirect("business_requests:business_dashboard")

    # ---------------------------------------------------------
    # CHECK BUSINESS PROFILE EDIT PERMISSION
    # ---------------------------------------------------------

    membership = (
        OrganizationMember.objects
        .filter(
            organization=organization,
            user=request.user,
            is_active=True,
        )
        .first()
    )

    can_edit_profile = (
        is_platform_administrator(request.user)
        or (
            membership
            and membership.role in ["owner", "admin"]
        )
    )

    if not can_edit_profile:
        messages.error(
            request,
            "Only organization Owners and Admins can edit the business profile."
        )
        return redirect("business_requests:business_dashboard")

    # ---------------------------------------------------------
    # UPDATE BUSINESS PROFILE
    # ---------------------------------------------------------

    if request.method == "POST":
        organization.name = request.POST.get("name", "").strip()
        organization.legal_name = request.POST.get("legal_name", "").strip() or None
        organization.phone = request.POST.get("phone", "").strip() or None
        organization.secondary_phone = (
            request.POST.get("secondary_phone", "").strip() or None
        )
        organization.email = request.POST.get("email", "").strip() or None
        organization.secondary_email = (
            request.POST.get("secondary_email", "").strip() or None
        )
        organization.website = request.POST.get("website", "").strip() or None
        organization.region = request.POST.get("region", "").strip() or None
        organization.city = request.POST.get("city", "").strip() or None
        organization.address = request.POST.get("address", "").strip() or None
        organization.postal_code = (
            request.POST.get("postal_code", "").strip() or None
        )
        organization.industry = request.POST.get("industry", "").strip() or None
        organization.description = (
            request.POST.get("description", "").strip() or None
        )
        organization.timezone = (
            request.POST.get("timezone", "").strip() or None
        )
        organization.language = (
            request.POST.get("language", "").strip() or None
        )

        country_id = request.POST.get("country")

        if country_id:
            try:
                organization.country = Country.objects.get(
                    id=country_id,
                    is_active=True,
                )
            except Country.DoesNotExist:
                messages.error(request, "Selected country is invalid.")
                return redirect("business_requests:business_profile")
        else:
            organization.country = None

        if "logo" in request.FILES:
            organization.logo = request.FILES["logo"]

        if not organization.name:
            messages.error(request, "Business name is required.")
            return redirect("business_requests:business_profile")

        organization.save()

        messages.success(
            request,
            "Business profile updated successfully."
        )

        return redirect("business_requests:business_profile")

    # ---------------------------------------------------------
    # DISPLAY BUSINESS PROFILE
    # ---------------------------------------------------------

    countries = Country.objects.filter(
        is_active=True
    ).order_by("name")

    context = {
        "organization": organization,
        "countries": countries,
    }

    return render(
        request,
        "business_requests/business_profile.html",
        context,
    )
@login_required
def department_management(request):
    organization = get_user_organization(request.user, request=request,)

    if not organization:
        messages.error(
            request,
            "Your account is not connected to a business organization."
        )
        return redirect("business_requests:business_dashboard")

    departments = Department.objects.filter(
        organization=organization
    ).order_by("name")

    return render(
        request,
        "business_requests/departments.html",
        {
            "organization": organization,
            "departments": departments,
        },
    )


@login_required
def department_add(request):
    """Create a department for the current organization."""

    organization = get_user_organization(request.user, request=request,)

    if not organization:
        messages.error(
            request,
            "Your account is not connected to a business organization."
        )
        return redirect("business_requests:business_dashboard")

    membership = (
        OrganizationMember.objects
        .filter(
            organization=organization,
            user=request.user,
            is_active=True,
        )
        .first()
    )

    if not request.user.is_superuser:
        if not membership or membership.role not in ["owner", "admin"]:
            messages.error(
                request,
                "You do not have permission to add departments."
            )
            return redirect("business_requests:department_management")

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        description = request.POST.get("description", "").strip()

        if not name:
            messages.error(
                request,
                "Department name is required."
            )

            return render(
                request,
                "business_requests/department_form.html",
                {
                    "organization": organization,
                    "department": None,
                    "form_title": "Add Department",
                },
            )

        if Department.objects.filter(
            organization=organization,
            name__iexact=name,
        ).exists():
            messages.error(
                request,
                f"A department named '{name}' already exists."
            )

            return render(
                request,
                "business_requests/department_form.html",
                {
                    "organization": organization,
                    "department": None,
                    "form_title": "Add Department",
                },
            )

        Department.objects.create(
            organization=organization,
            name=name,
            description=description,
            is_active=True,
        )

        messages.success(
            request,
            f"Department '{name}' was created successfully."
        )

        return redirect(
            "business_requests:department_management"
        )

    return render(
        request,
        "business_requests/department_form.html",
        {
            "organization": organization,
            "department": None,
            "form_title": "Add Department",
        },
    )


@login_required
def department_edit(request, department_id):
    """
    Edit a department belonging to the current organization.

    Only organization owners and administrators can edit departments.
    """

    print("\n========== DEPARTMENT EDIT DEBUG ==========")
    print("USER:", request.user.username)
    print("USER ID:", request.user.id)
    print("SUPERUSER:", request.user.is_superuser)
    print("DEPARTMENT ID:", department_id)

    # Show the user's organization memberships
    memberships_debug = list(
        request.user.organization_memberships.values(
            "organization_id",
            "organization__name",
            "role",
            "is_active",
        )
    )

    print("ORG MEMBERSHIPS:", memberships_debug)

    # ---------------------------------------------------------
    # STEP 1: Get the user's organization
    # ---------------------------------------------------------

    organization = get_user_organization(request.user, request=request,)

    print(
        "RESOLVED ORGANIZATION:",
        organization.id if organization else None,
    )

    print(
        "RESOLVED ORGANIZATION NAME:",
        organization.name if organization else None,
    )

    if not organization:
        print("RESULT: NO ORGANIZATION - REDIRECTING TO DASHBOARD")
        print("==========================================\n")

        messages.error(
            request,
            "Your account is not connected to a business organization."
        )

        return redirect(
            "business_requests:business_dashboard"
        )

    # ---------------------------------------------------------
    # STEP 2: Check organization membership
    # ---------------------------------------------------------

    membership = (
        OrganizationMember.objects
        .filter(
            organization=organization,
            user=request.user,
            is_active=True,
        )
        .first()
    )

    print(
        "MEMBERSHIP:",
        membership.id if membership else None,
    )

    print(
        "MEMBERSHIP ROLE:",
        membership.role if membership else None,
    )

    # ---------------------------------------------------------
    # STEP 3: Check permission
    # ---------------------------------------------------------

    if not request.user.is_superuser:

        if not membership:
            print("RESULT: NO ACTIVE MEMBERSHIP")
            print("REDIRECTING TO DEPARTMENTS")
            print("==========================================\n")

            messages.error(
                request,
                "You are not an active member of this organization."
            )

            return redirect(
                "business_requests:department_management"
            )

        if membership.role not in ["owner", "admin"]:
            print(
                "RESULT: INSUFFICIENT ROLE:",
                membership.role,
            )

            print("REDIRECTING TO DEPARTMENTS")
            print("==========================================\n")

            messages.error(
                request,
                "You do not have permission to edit departments."
            )

            return redirect(
                "business_requests:department_management"
            )

    # ---------------------------------------------------------
    # STEP 4: Get department
    # ---------------------------------------------------------

    department = get_object_or_404(
        Department,
        id=department_id,
        organization=organization,
    )

    print(
        "DEPARTMENT FOUND:",
        department.id,
        department.name,
    )

    # ---------------------------------------------------------
    # STEP 5: Handle form submission
    # ---------------------------------------------------------

    if request.method == "POST":

        name = request.POST.get("name", "").strip()
        description = request.POST.get("description", "").strip()

        print("POST NAME:", name)
        print("POST DESCRIPTION:", description)

        # Validate department name
        if not name:

            messages.error(
                request,
                "Department name is required."
            )

            return render(
                request,
                "business_requests/department_form.html",
                {
                    "organization": organization,
                    "department": department,
                    "form_title": "Edit Department",
                },
            )

        # -----------------------------------------------------
        # Prevent duplicate department names
        # -----------------------------------------------------

        duplicate = (
            Department.objects
            .filter(
                organization=organization,
                name__iexact=name,
            )
            .exclude(
                id=department.id
            )
            .exists()
        )

        if duplicate:

            messages.error(
                request,
                f"A department named '{name}' already exists."
            )

            return render(
                request,
                "business_requests/department_form.html",
                {
                    "organization": organization,
                    "department": department,
                    "form_title": "Edit Department",
                },
            )

        # -----------------------------------------------------
        # Update department
        # -----------------------------------------------------

        department.name = name
        department.description = description

        department.save()

        print(
            "DEPARTMENT UPDATED:",
            department.id,
            department.name,
        )

        messages.success(
            request,
            f"Department '{department.name}' was updated successfully."
        )

        print(
            "RESULT: SUCCESS - REDIRECTING TO DEPARTMENTS"
        )

        print("==========================================\n")

        return redirect(
            "business_requests:department_management"
        )

    # ---------------------------------------------------------
    # STEP 6: Display edit form
    # ---------------------------------------------------------

    print(
        "RESULT: DISPLAYING EDIT FORM"
    )

    print("==========================================\n")

    return render(
        request,
        "business_requests/department_form.html",
        {
            "organization": organization,
            "department": department,
            "form_title": "Edit Department",
        },
    )
@login_required
def department_toggle(request, department_id):
    """Activate or deactivate a department."""


    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    organization = get_user_organization(request.user, request=request,)

    if not organization:
        messages.error(
            request,
            "Your account is not connected to a business organization."
        )
        return redirect("business_requests:business_dashboard")

    membership = (
        OrganizationMember.objects
        .filter(
            organization=organization,
            user=request.user,
            is_active=True,
        )
        .first()
    )

    if not request.user.is_superuser:
        if not membership or membership.role not in ["owner", "admin"]:
            messages.error(
                request,
                "You do not have permission to change department status."
            )
            return redirect("business_requests:department_management")

    department = get_object_or_404(
        Department,
        id=department_id,
        organization=organization,
    )

    department.is_active = not department.is_active
    department.save(update_fields=["is_active", "updated_at"])

    status = "activated" if department.is_active else "deactivated"

    messages.success(
        request,
        f"Department '{department.name}' has been {status}."
    )

    return redirect(
        "business_requests:department_management"
    )



@login_required
def upload_category_questions(request):
    """
    Platform Administrator:
    Upload an Excel file containing request categories
    and customer questions for a selected organization.
    """

    if not is_platform_administrator(request.user):

        messages.error(
            request,
            "You are not authorized to access this page.",
        )

        return redirect("business_requests:dashboard")

    if request.method == "POST":

        form = CategoryQuestionsUploadForm(
            request.POST,
            request.FILES,
        )

        if form.is_valid():

            organization = form.cleaned_data["organization"]
            excel_file = form.cleaned_data["excel_file"]

            try:

                result = import_categories_from_excel(
                    excel_file,
                    organization,
                )

                messages.success(
                    request,
                    (
                        f"Import completed successfully for "
                        f"{organization.name}."
                    ),
                )

                return render(
                    request,
                    "business_requests/upload_category_questions.html",
                    {
                        "form": CategoryQuestionsUploadForm(),
                        "organization": organization,
                        "result": result,
                    },
                )

            except ValueError as exc:

                messages.error(
                    request,
                    f"Import failed: {exc}",
                )

            except Exception:

                logger.exception(
                    "Category question import failed "
                    "for organization %s",
                    organization.id,
                )

                messages.error(
                    request,
                    (
                        "The import could not be completed. "
                        "Please check the Excel file and try again."
                    ),
                )

        else:

            messages.error(
                request,
                "Please correct the errors below and try again.",
            )

    else:

        form = CategoryQuestionsUploadForm()

    return render(
        request,
        "business_requests/upload_category_questions.html",
        {
            "form": form,
        },
    )

# =========================================================
# PLATFORM ADMINISTRATION: ORGANIZATION MANAGEMENT
# =========================================================

@login_required
def organization_management(request):
    """List organizations for platform administrators only."""
    if not is_platform_administrator(request.user):
        return HttpResponseForbidden("You are not authorized to manage organizations.")

    organizations = Organization.objects.all().prefetch_related("members").order_by("name")
    return render(
        request,
        "business_requests/organization_management.html",
        {"organizations": organizations},
    )



@login_required
def organization_owners(request):
    """Read-only list of organization owners for platform administrators."""
    if not is_platform_administrator(request.user):
        return HttpResponseForbidden(
            "You are not authorized to view organization owners."
        )

    owners = (
        OrganizationMember.objects
        .filter(role="owner")
        .select_related("organization", "user")
        .order_by("organization__name", "user__username")
    )

    return render(
        request,
        "business_requests/organization_owners.html",
        {"owners": owners},
    )



@login_required
@transaction.atomic
def organization_create(request):
    """Create a tenant organization without creating its owner account yet."""
    if not is_platform_administrator(request.user):
        return HttpResponseForbidden(
            "You are not authorized to create organizations."
        )

    countries = Country.objects.filter(
        is_active=True
    ).order_by("name")

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        legal_name = request.POST.get("legal_name", "").strip()
        phone = request.POST.get("phone", "").strip()
        email = request.POST.get("email", "").strip()
        country_id = request.POST.get("country", "").strip()
        region = request.POST.get("region", "").strip()
        city = request.POST.get("city", "").strip()
        address = request.POST.get("address", "").strip()
        industry = request.POST.get("industry", "").strip()
        status = request.POST.get("status", "active").strip()

        errors = []

        if not name:
            errors.append("Organization name is required.")
        elif Organization.objects.filter(name__iexact=name).exists():
            errors.append(
                "An organization with this name already exists."
            )

        valid_statuses = {
            value for value, label in Organization.STATUS_CHOICES
        }

        if status not in valid_statuses:
            errors.append("Select a valid organization status.")

        country = None
        if country_id:
            country = countries.filter(pk=country_id).first()
            if country is None:
                errors.append("Select a valid country.")

        if errors:
            for error in errors:
                messages.error(request, error)
        else:
            organization = Organization.objects.create(
                name=name,
                legal_name=legal_name or None,
                organization_type="business",
                phone=phone or None,
                email=email or None,
                country=country,
                region=region or None,
                city=city or None,
                address=address or None,
                industry=industry or None,
                status=status,
                is_verified=False,
                created_by=request.user,
                updated_by=request.user,
            )

            messages.success(
                request,
                f"Organization '{organization.name}' was created. "
                "You can now create its owner account.",
            )

            return redirect(
                "business_requests:organization_management"
            )

    return render(
        request,
        "business_requests/organization_create.html",
        {
            "countries": countries,
            "status_choices": Organization.STATUS_CHOICES,
        },
    )





@login_required
@transaction.atomic
def organization_create_owner(request, organization_id):
    """Create an organization owner and send secure onboarding notifications."""

    if not is_platform_administrator(request.user):
        return HttpResponseForbidden(
            "You are not authorized to create organization owners."
        )

    organization = get_object_or_404(
        Organization,
        pk=organization_id,
    )

    if organization.organization_type == "platform_owner":
        messages.error(
            request,
            "An owner account cannot be created for the platform-owner organization here.",
        )
        return redirect("business_requests:organization_management")

    existing_owner = (
        OrganizationMember.objects.filter(
            organization=organization,
            role="owner",
            is_active=True,
        )
        .select_related("user")
        .first()
    )

    if request.method == "POST":

        username = request.POST.get("username", "").strip()
        email = request.POST.get("email", "").strip().lower()
        full_name = request.POST.get("full_name", "").strip()
        phone_number = request.POST.get("phone_number", "").strip()

        errors = []

        # -------------------------------------------------
        # VALIDATION
        # -------------------------------------------------

        if existing_owner:
            errors.append(
                "This organization already has an active owner. "
                "Use the existing account or deactivate its owner membership first."
            )

        if not username:
            errors.append("Username is required.")

        elif User.objects.filter(username__iexact=username).exists():
            errors.append("That username is already in use.")

        # Email is mandatory for secure account activation.
        if not email:
            errors.append(
                "Owner's email address is required for secure account activation."
            )
        else:
            from django.core.validators import validate_email
            from django.core.exceptions import ValidationError

            try:
                validate_email(email)
            except ValidationError:
                errors.append("Enter a valid owner email address.")

            if User.objects.filter(email__iexact=email).exists():
                errors.append("That email address is already in use.")

        if not phone_number:
            errors.append("Owner's WhatsApp phone number is required.")

        if errors:
            for error in errors:
                messages.error(request, error)

        else:

            # -------------------------------------------------
            # CREATE OWNER USER ACCOUNT
            # -------------------------------------------------

            user = User(
                username=username,
                email=email,
                first_name=(
                    full_name.split(" ", 1)[0]
                    if full_name else ""
                ),
                last_name=(
                    full_name.split(" ", 1)[1]
                    if " " in full_name else ""
                ),
                is_active=True,
                is_staff=False,
                is_superuser=False,
            )

            # Never generate or send a temporary password.
            user.set_unusable_password()
            user.save()

            # -------------------------------------------------
            # CREATE ORGANIZATION MEMBERSHIP
            # -------------------------------------------------

            membership = OrganizationMember.objects.create(
                organization=organization,
                user=user,
                role="owner",
                is_active=True,
                phone_number=phone_number,
                must_change_password=False,
            )

            organization.updated_by = request.user
            organization.save(
                update_fields=["updated_by", "updated_at"]
            )

            # -------------------------------------------------
            # SEND ONBOARDING NOTIFICATIONS AFTER COMMIT
            # -------------------------------------------------

            def send_owner_onboarding():

                import re

                from django.conf import settings
                from django.core.mail import send_mail
                from django.urls import reverse
                from django.utils.encoding import force_bytes
                from django.utils.http import urlsafe_base64_encode
                from django.contrib.auth.tokens import default_token_generator




                owner_name = full_name or username

                # =============================================
                # 1. SECURE EMAIL ACTIVATION
                # =============================================

                email_sent = False
                email_error = ""

                try:
                    uid = urlsafe_base64_encode(
                        force_bytes(user.pk)
                    )

                    token = default_token_generator.make_token(user)

                    reset_path = reverse(
                        "accounts:password_reset_confirm",
                        kwargs={
                            "uidb64": uid,
                            "token": token,
                        },
                    )

                    activation_url = request.build_absolute_uri(
                        reset_path
                    )

                    subject = "Set up your Faltasi owner account"

                    email_body = (
                        f"Hello {owner_name},\n\n"
                        f"Your organization owner account for "
                        f"{organization.name} has been created.\n\n"
                        f"Username: {username}\n\n"
                        "To create your password securely, open "
                        "this one-time link:\n"
                        f"{activation_url}\n\n"
                        "For your security, this link expires and can "
                        "only be used once. Do not forward it or share "
                        "it with anyone. If you did not expect this "
                        "account, contact Faltasi Innovations Limited.\n\n"
                        "Faltasi Innovations Limited"
                    )

                    sent_count = send_mail(
                        subject,
                        email_body,
                        getattr(
                            settings,
                            "DEFAULT_FROM_EMAIL",
                            None,
                        ),
                        [email],
                        fail_silently=False,
                    )

                    if sent_count < 1:
                        raise RuntimeError(
                            "Email backend did not confirm sending the message."
                        )

                    email_sent = True

                except Exception as exc:
                    email_error = str(exc)[:1000]

                    print(
                        "OWNER ACTIVATION EMAIL ERROR:",
                        email_error,
                    )

                # =============================================
                # 2. NORMALIZE WHATSAPP RECIPIENT
                # =============================================

                recipient = re.sub(
                    r"[^\d+]",
                    "",
                    phone_number,
                )

                if recipient.startswith("+"):
                    recipient = recipient[1:]

                elif recipient.startswith("0"):
                    recipient = "255" + recipient[1:]

                # =============================================
                # 3. CREATE WHATSAPP AUDIT RECORD
                # =============================================

                log = OrganizationOnboardingMessage.objects.create(
                    organization=organization,
                    membership=membership,
                    recipient_phone=recipient,
                    status="pending",
                    attempt_number=1,
                )

                # =============================================
                # 4. FIND FALTASI PLATFORM-OWNER WHATSAPP
                # =============================================

                faltasi_whatsapp = (
                    WhatsAppPhoneNumber.objects
                    .select_related(
                        "organization",
                        "whatsapp_business_account",
                    )
                    .filter(
                        organization__organization_type="platform_owner",
                        organization__status="active",
                        status="connected",
                        is_active=True,
                        whatsapp_business_account__status="connected",
                        whatsapp_business_account__is_active=True,
                    )
                    .order_by("-is_default", "id")
                    .first()
                )

                if not faltasi_whatsapp:

                    log.status = "failed"

                    log.error_message = (
                        "No active connected WhatsApp phone number "
                        "was found for Faltasi's platform-owner organization."
                    )

                    log.attempted_at = timezone.now()

                    log.save(
                        update_fields=[
                            "status",
                            "error_message",
                            "attempted_at",
                        ]
                    )

                    messages.warning(
                        request,
                        "Faltasi's WhatsApp connection was unavailable. "
                        "The owner account was still created."
                    )

                else:

                    # =========================================
                    # 5. SEND APPROVED META TEMPLATE
                    # =========================================

                    template_name = getattr(
                        settings,
                        "WHATSAPP_ONBOARDING_TEMPLATE_NAME",
                        "faltasi_owner_welcome",
                    )

                    template_language = getattr(
                        settings,
                        "WHATSAPP_ONBOARDING_TEMPLATE_LANGUAGE",
                        "en_US",
                    )

                    # Approved template variables:
                    # {{1}} = Owner's name
                    # {{2}} = Organization name

                    components = [
                        {
                            "type": "body",
                            "parameters": [
                                {
                                    "type": "text",
                                    "text": owner_name,
                                },
                                {
                                    "type": "text",
                                    "text": organization.name,
                                },
                            ],
                        }
                    ]

                    response = send_whatsapp_template(
                        whatsapp_phone=faltasi_whatsapp,
                        phone_number=recipient,
                        template_name=template_name,
                        language_code=template_language,
                        components=components,
                    )

                    # =========================================
                    # 6. RECORD META RESPONSE
                    # =========================================

                    if (
                        response is not None
                        and response.status_code == 200
                    ):

                        try:
                            response_data = response.json()
                        except ValueError:
                            response_data = {}

                        provider_message_id = None

                        response_messages = response_data.get(
                            "messages",
                            [],
                        )

                        if response_messages:
                            provider_message_id = (
                                response_messages[0].get("id")
                            )

                        log.status = "accepted"

                        log.provider_message_id = provider_message_id

                        log.error_message = ""

                        log.attempted_at = timezone.now()

                        log.save(
                            update_fields=[
                                "status",
                                "provider_message_id",
                                "error_message",
                                "attempted_at",
                            ]
                        )

                        messages.success(
                            request,
                            "The approved Faltasi owner welcome "
                            "WhatsApp template was accepted by Meta."
                        )

                        print(
                            "OWNER WHATSAPP TEMPLATE ACCEPTED:",
                            provider_message_id,
                        )

                    else:

                        log.status = "failed"

                        if response is not None:
                            error_text = response.text[:900]
                        else:
                            error_text = (
                                "No response received from WhatsApp API."
                            )

                        log.error_message = error_text

                        log.attempted_at = timezone.now()

                        log.save(
                            update_fields=[
                                "status",
                                "error_message",
                                "attempted_at",
                            ]
                        )

                        messages.warning(
                            request,
                            "The owner account was created, but the "
                            "WhatsApp welcome message could not be sent. "
                            "Check the WhatsApp connection and Meta response."
                        )

                        print(
                            "OWNER WHATSAPP TEMPLATE FAILED:",
                            error_text,
                        )

                # =============================================
                # 7. REPORT EMAIL RESULT INDEPENDENTLY
                # =============================================

                if email_sent:

                    messages.success(
                        request,
                        f"A secure password-setup link was sent to {email}.",
                    )

                else:

                    messages.warning(
                        request,
                        "Owner account was created, but the activation "
                        "email failed. Check the email configuration."
                    )

                    print(
                        "OWNER EMAIL FAILURE:",
                        email_error,
                    )

            # Run notifications only after the database commits.
            transaction.on_commit(send_owner_onboarding)

            messages.success(
                request,
                f"Owner account '{username}' was created for "
                f"{organization.name}. Secure email activation "
                "will be attempted."
            )

            return redirect(
                "business_requests:organization_management"
            )

    return render(
        request,
        "business_requests/organization_owner_create.html",
        {
            "organization": organization,
            "existing_owner": existing_owner,
        },
    )



@login_required
@transaction.atomic
def organization_toggle_status(request, organization_id):
    """Change a tenant organization's status; platform-owner status is protected."""
    if not is_platform_administrator(request.user):
        return HttpResponseForbidden("You are not authorized to change organization status.")
    if request.method != "POST":
        return redirect("business_requests:organization_management")

    organization = get_object_or_404(Organization, pk=organization_id)
    if organization.organization_type == "platform_owner":
        messages.error(request, "The platform-owner organization cannot be changed here.")
        return redirect("business_requests:organization_management")

    new_status = request.POST.get("status", "").strip()
    if new_status not in {"pending", "active", "inactive", "suspended"}:
        messages.error(request, "Invalid organization status.")
    else:
        organization.status = new_status
        organization.updated_by = request.user
        organization.save(update_fields=["status", "updated_by", "updated_at"])
        messages.success(request, f"{organization.name} status changed to {organization.get_status_display()}.")
    return redirect("business_requests:organization_management")

@login_required
def gis_daily_report(request):
    """Daily location report for the active organization."""
    from datetime import date

    organization = get_user_organization(request.user, request=request)
    if not organization:
        return HttpResponseForbidden("No active organization.")

    is_active_member = OrganizationMember.objects.filter(
        organization=organization, user=request.user, is_active=True
    ).exists()
    if not is_active_member and not is_platform_administrator(request.user):
        return HttpResponseForbidden("You are not an active member of this organization.")

    raw_date = request.GET.get("date", "").strip()
    try:
        report_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except ValueError:
        report_date = timezone.localdate()

    records = WhatsAppLocationRecord.objects.filter(
        organization=organization, is_deleted=False, created_at__date=report_date
    ).order_by("created_at")

    context = {
        "organization": organization,
        "report_date": report_date,
        "records": records,
        "total_count": records.count(),
        "approved_count": records.filter(status="approved").count(),
        "pending_count": records.filter(status="pending_review").count(),
        "rejected_count": records.filter(status="rejected").count(),
        "excel_url": "business_requests:gis_daily_report_excel",
    }
    return render(request, "business_requests/gis_daily_report.html", context)


@login_required
def gis_daily_report_excel(request):
    """Export the active organization's selected daily report to XLSX."""
    from datetime import date
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    organization = get_user_organization(request.user, request=request)
    if not organization:
        return HttpResponseForbidden("No active organization.")
    is_active_member = OrganizationMember.objects.filter(
        organization=organization, user=request.user, is_active=True
    ).exists()
    if not is_active_member and not is_platform_administrator(request.user):
        return HttpResponseForbidden("You are not an active member of this organization.")

    raw_date = request.GET.get("date", "").strip()
    try:
        report_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except ValueError:
        return JsonResponse({"error": "Invalid report date. Use YYYY-MM-DD."}, status=400)

    records = WhatsAppLocationRecord.objects.filter(
        organization=organization, is_deleted=False, created_at__date=report_date
    ).order_by("created_at")

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Daily Locations"
    sheet.append([f"{organization.name} - Daily Location Report - {report_date.isoformat()}"])
    sheet.append(["Reference", "Subject", "Subject Phone", "Contact Person", "Collector", "Location", "Address", "Latitude", "Longitude", "Status", "Source", "Created At", "Collected At"])
    for cell in sheet[2]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="263D65")
        cell.alignment = Alignment(wrap_text=True)
    for record in records:
        sheet.append([str(record.reference), record.subject_name, record.subject_phone, record.contact_person_name, record.collector_name, record.location_name, record.location_address, float(record.latitude), float(record.longitude), record.get_status_display(), record.get_source_display(), timezone.localtime(record.created_at).strftime("%Y-%m-%d %H:%M:%S"), timezone.localtime(record.collected_at).strftime("%Y-%m-%d %H:%M:%S") if record.collected_at else ""])
    for column in sheet.columns:
        max_length = min(max(len(str(cell.value or "")) for cell in column) + 2, 40)
        sheet.column_dimensions[get_column_letter(column[0].column)].width = max(max_length, 12)
    sheet.freeze_panes = "A3"
    sheet.auto_filter.ref = sheet.dimensions

    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="gis_daily_report_{report_date.isoformat()}.xlsx"'
    workbook.save(response)
    return response