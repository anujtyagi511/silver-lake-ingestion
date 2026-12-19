from rest_framework import serializers


class MemberLookupRequestSerializer(serializers.Serializer):
    mbr_id = serializers.CharField(max_length=160, trim_whitespace=True)
    source = serializers.CharField(max_length=80, required=False, allow_blank=False, trim_whitespace=True)


class MemberSearchRequestSerializer(serializers.Serializer):
    care_manager = serializers.CharField(max_length=160, required=False, allow_blank=False, trim_whitespace=True)
    page = serializers.IntegerField(min_value=1, default=1)
    page_size = serializers.IntegerField(min_value=1, max_value=100, default=50)


class ContactEligibilitySerializer(serializers.Serializer):
    eligible_for_outreach = serializers.BooleanField()
    blocking_reasons = serializers.ListField(child=serializers.CharField())
    allowed_channels = serializers.ListField(child=serializers.CharField())


class MemberResponseSerializer(serializers.Serializer):
    mbr_id = serializers.CharField()
    source = serializers.CharField()
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    birth_year = serializers.IntegerField(allow_null=True)
    sex = serializers.CharField()
    phone = serializers.CharField(allow_blank=True)
    preferred_language = serializers.CharField()
    risk_tier = serializers.IntegerField(allow_null=True)
    open_gaps = serializers.ListField(child=serializers.CharField())
    care_manager = serializers.CharField(allow_null=True)
    last_contact_at = serializers.DateTimeField(allow_null=True)
    last_contact_outcome = serializers.CharField(allow_null=True, allow_blank=True)
    enrollment_status = serializers.CharField()
    contact_eligibility = ContactEligibilitySerializer()


class MemberSearchResponseSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    results = MemberResponseSerializer(many=True)


class WorklistMemberResponseSerializer(serializers.Serializer):
    mbr_id = serializers.CharField()
    source = serializers.CharField()
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    phone = serializers.CharField(allow_blank=True)
    care_manager = serializers.CharField(allow_null=True)
    risk_tier = serializers.IntegerField(allow_null=True)
    open_gaps = serializers.ListField(child=serializers.CharField())
    last_contact_at = serializers.DateTimeField(allow_null=True)
    last_contact_outcome = serializers.CharField(allow_null=True, allow_blank=True)
    eligible_for_outreach = serializers.BooleanField()
    allowed_channels = serializers.ListField(child=serializers.CharField())


class WorklistResponseSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    page = serializers.IntegerField()
    page_size = serializers.IntegerField()
    results = WorklistMemberResponseSerializer(many=True)


class OutreachExportResponseSerializer(serializers.Serializer):
    events = serializers.ListField(child=serializers.DictField())
    next_cursor = serializers.CharField()
    has_more = serializers.BooleanField()
