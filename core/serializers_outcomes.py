import re

from rest_framework import serializers

from core.models import GoldenMember


class OutcomeRequestSerializer(serializers.Serializer):
    mbr_id = serializers.CharField(max_length=160, trim_whitespace=True)
    source = serializers.CharField(max_length=80, trim_whitespace=True)
    outcome = serializers.ChoiceField(choices=[choice.value for choice in GoldenMember.ContactOutcome])
    occurred_at = serializers.DateTimeField()
    channel = serializers.ChoiceField(choices=("phone", "sms"), required=False, allow_null=True, allow_blank=True)

    def validate(self, attrs):
        raw_occurred_at = self.initial_data.get("occurred_at")
        if not isinstance(raw_occurred_at, str) or not re.search(r"(?:Z|[+-]\d{2}:?\d{2})$", raw_occurred_at):
            raise serializers.ValidationError({"occurred_at": "timezone_required"})
        return attrs


class OutcomeResponseSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    mbr_id = serializers.CharField()
    source = serializers.CharField()
    outcome = serializers.CharField()
    occurred_at = serializers.DateTimeField()
    channel = serializers.CharField(allow_blank=True)
    status = serializers.ChoiceField(choices=("created", "replayed"))
