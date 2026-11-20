from app.models import Ambulance, Emergency, Incident, Notification, User
from app.security import hash_password


def seed_demo_data(db):
    if db.query(User).first():
        return
    users = [
        User(name="Demo Administrator", email="admin@ers.local", password_hash=hash_password("DemoPass123!"), role="admin"),
        User(name="Demo Dispatcher", email="dispatch@ers.local", password_hash=hash_password("DemoPass123!"), role="operator"),
        User(name="A. Kumar", email="driver@ers.local", password_hash=hash_password("DemoPass123!"), role="driver"),
    ]
    db.add_all(users)
    db.add_all([
        Ambulance(vehicle_number="ERS-101", driver_name="A. Kumar", status="Available", node_id="central"),
        Ambulance(vehicle_number="ERS-204", driver_name="M. Patel", status="En Route", node_id="lake"),
        Ambulance(vehicle_number="ERS-305", driver_name="S. Rao", status="Available", node_id="north"),
    ])
    db.add_all([
        Emergency(reference="ER-DEMO-001", category="Cardiac", priority="Critical", pickup_node="market", destination_node="hospital", status="Ambulance Assigned", ambulance_id=1),
        Emergency(reference="ER-DEMO-002", category="Road injury", priority="High", pickup_node="north", destination_node="hospital", status="Pending"),
    ])
    db.add_all([
        Incident(incident_type="Traffic", edge_id="market-lake", severity=3, description="Heavy congestion reported", status="Active"),
        Incident(incident_type="Accident", edge_id="central-market", severity=2, description="Minor collision; lane partially affected", status="Reported"),
    ])
    db.add(Notification(category="system", message="Demo environment is active. All locations and traffic are simulated."))
    db.commit()
