from uuid import UUID

from majordom_integration_sdk.schemas.event import DeviceParameterChange
from zigpy.zcl import AttributeReportedEvent, AttributeUpdatedEvent, Cluster
from zigpy.zcl.clusters.security import IasZone

from .zigbee_spec import is_security_key


class ZBAttributeUpdatedListener:
    def __init__(self, controller, physical_id: UUID, cluster: Cluster):
        self._controller = controller
        self._physical_id = physical_id
        self._cluster = cluster
        # The device's own reports, and what a quirk makes of them: zigpy's older `attribute_updated` listener call
        # comes for the second only
        self._unsubscribe = [
            cluster.on_event(event_type.event_type, self.attribute_did_change)
            for event_type in (AttributeReportedEvent, AttributeUpdatedEvent)
        ]
        cluster.add_listener(self)

    def remove(self):
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._cluster.remove_listener(self)

    def attribute_did_change(self, change: AttributeReportedEvent | AttributeUpdatedEvent):
        cluster, attribute_id = self._cluster, change.attribute_id
        attribute = cluster.attributes.get(attribute_id)
        if attribute is None or is_security_key(attribute):  # unknown: a vendor's raw message, a quirk reads it
            return
        endpoint_id = cluster.endpoint.endpoint_id
        parameter_id = self._controller._mapper.attribute_parameter_uuid(
            self._physical_id, endpoint_id, cluster.cluster_id, attribute_id
        )
        event = DeviceParameterChange(
            physical_id=self._physical_id,
            parameter_id=parameter_id,
            value=self._controller._mapper.attribute_value(cluster.cluster_id, attribute_id, change.value),
        )

        self._controller._create_task(self._controller.output.controller_did_receive_events(self._controller, [event]))

    def cluster_command(self, _tsn, command_id, args):
        """An IAS zone (motion, contact, leak, smoke) tells its alarms in a command, not in a report."""
        if self._cluster.cluster_id != IasZone.cluster_id:
            return
        if command_id == IasZone.ClientCommandDefs.status_change_notification.id:
            self._cluster.update_attribute(IasZone.AttributeDefs.zone_status.id, args[0])
        elif command_id == IasZone.ClientCommandDefs.enroll.id:
            self._controller._create_task(self._controller.enroll(self._cluster))
